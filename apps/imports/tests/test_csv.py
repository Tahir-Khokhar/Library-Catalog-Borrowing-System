"""CSV import: validation, preview, atomic commit, rollback, limits."""

from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.catalog.models import Book
from apps.imports import services
from apps.imports.models import ImportBatch
from core.exceptions import ServiceError
from tests.helpers import FakeUpload, csv_bytes, make_staff_user, valid_isbn13

User = get_user_model()


class ValidationTests(TestCase):
    def test_valid_rows_parsed(self):
        isbn = valid_isbn13()
        report = services.parse_and_validate(
            csv_bytes(f"A Book,{isbn},Auth One;Auth Two,Press,Sci-Fi,2019,2").decode()
        )
        self.assertEqual(len(report["rows"]), 1)
        row = report["rows"][0]
        self.assertEqual(row["title"], "A Book")
        self.assertEqual(row["isbn_13"], isbn)
        self.assertEqual(row["authors"], ["Auth One", "Auth Two"])
        self.assertEqual(row["copies"], 2)

    def test_missing_headers_fatal(self):
        bad = "name,isbn\nFoo,123\n"
        with self.assertRaises(ServiceError) as ctx:
            services.parse_and_validate(bad)
        self.assertIn("Missing required column", str(ctx.exception))

    def test_header_case_insensitive(self):
        text = "TITLE,ISBN,AUTHOR,PUBLISHER,CATEGORY,PUBLICATION_YEAR,COPIES\nX,,,,,,\n"
        report = services.parse_and_validate(text)
        self.assertEqual(len(report["rows"]), 1)

    def test_empty_file_fatal(self):
        with self.assertRaises(ServiceError):
            services.parse_and_validate("")
        with self.assertRaises(ServiceError):
            services.parse_and_validate("title,isbn\n")

    def test_row_errors_reported_with_row_numbers(self):
        text = csv_bytes(
            ",,Auth,,,,",  # missing title (empty first cell)
            "Bad Isbn,X,,Press,,2050,1",  # invalid ISBN (year 2050 is valid)
            "Bad Copies,,Auth,,,,99",  # copies out of range
        ).decode()
        report = services.parse_and_validate(text)
        self.assertEqual(len(report["row_errors"]), 3)
        self.assertEqual([e["row"] for e in report["row_errors"]], [2, 3, 4])
        self.assertTrue(any("title is required" in e["errors"][0] for e in report["row_errors"]))

    def test_invalid_isbn_checksum_reported(self):
        text = csv_bytes("Some Book,9780306406150,Auth,,,").decode()
        report = services.parse_and_validate(text)
        self.assertEqual(len(report["row_errors"]), 1)
        self.assertIn("checksum", report["row_errors"][0]["errors"][0])

    def test_duplicate_isbn_within_file_reported(self):
        isbn = valid_isbn13()
        text = csv_bytes(
            f"First,{isbn},A,,,",
            f"Second,{isbn},B,,,",
        ).decode()
        report = services.parse_and_validate(text)
        self.assertEqual(len(report["row_errors"]), 1)
        self.assertIn("duplicate", report["row_errors"][0]["errors"][0])

    def test_blank_rows_skipped(self):
        text = csv_bytes("", f"Book,{valid_isbn13()},A,,,", "").decode()
        report = services.parse_and_validate(text)
        self.assertEqual(report["skipped_rows"], 2)
        self.assertEqual(len(report["rows"]), 1)

    def test_row_count_limit_fatal(self):
        rows = "\n".join(f"Book {i},,A,,," for i in range(1001))
        text = "title,isbn,author,publisher,category,publication_year,copies\n" + rows + "\n"
        with self.assertRaises(ServiceError) as ctx:
            services.parse_and_validate(text)
        self.assertIn("1000", str(ctx.exception))


class EncodingAndSizeTests(TestCase):
    def test_non_utf8_rejected(self):
        latin1 = csv_bytes(f"Buch über Titel,{valid_isbn13()},A,,,").decode().encode("latin-1")
        with self.assertRaises(ServiceError) as ctx:
            services._decode_upload(FakeUpload("books.csv", latin1))
        self.assertIn("UTF-8", str(ctx.exception))

    def test_oversized_file_rejected(self):
        with override_settings(IMPORT_MAX_FILE_BYTES=64):
            big = b"title,isbn,author,publisher,category,publication_year,copies\n" + b"X" * 200
            with self.assertRaises(ServiceError):
                services._decode_upload(FakeUpload("books.csv", big))

    def test_binary_content_rejected(self):
        binary = csv_bytes("Book,,,,,,") + b"\x00\x01\x02"
        with self.assertRaises(ServiceError):
            services._decode_upload(FakeUpload("books.csv", binary))

    def test_utf8_bom_tolerated(self):
        text = csv_bytes(f"Book,{valid_isbn13()},A,,,").decode()
        upload = FakeUpload("books.csv", b"\xef\xbb\xbf" + text.encode("utf-8"))
        decoded = services._decode_upload(upload)
        self.assertTrue(decoded.startswith("title"))


class PreviewCommitTests(TestCase):
    def _upload(self, data: bytes):
        return FakeUpload("books.csv", data)

    def test_preview_writes_no_catalog_rows(self):
        isbn = valid_isbn13()
        upload = self._upload(csv_bytes(f"Preview Book,{isbn},A,,,2019,3"))
        batch = services.run_preview(uploaded_file=upload, staff_user=None)
        self.assertEqual(batch.status, ImportBatch.Status.PREVIEWED)
        self.assertFalse(Book.objects.filter(title="Preview Book").exists())
        self.assertEqual(batch.summary["rows"][0]["copies"], 3)

    def test_commit_creates_books_and_copies(self):
        isbn = valid_isbn13()
        upload = self._upload(csv_bytes(f"Committed Book,{isbn},A,,,2019,2"))
        batch = services.run_preview(uploaded_file=upload, staff_user=None)
        batch = services.run_commit(batch_id=batch.pk, staff_user=None)
        book = Book.objects.get(title="Committed Book")
        self.assertEqual(book.copies.count(), 2)
        self.assertEqual(batch.summary["created"], 1)

    def test_commit_updates_existing_book(self):
        isbn = valid_isbn13()
        existing = Book.objects.create(title="Existing", isbn_13=isbn)
        upload = self._upload(csv_bytes(f"Existing Renamed,{isbn},New Author,,,2005,"))
        batch = services.run_preview(uploaded_file=upload, staff_user=None)
        services.run_commit(batch_id=batch.pk, staff_user=None)
        existing.refresh_from_db()
        self.assertEqual(existing.title, "Existing Renamed")
        self.assertEqual(existing.authors.first().name, "New Author")

    def test_commit_rolls_back_on_fatal_failure(self):
        """A fatal failure during the commit stage must leave no half-imported
        data and mark the batch FAILED."""
        upload = self._upload(csv_bytes(f"Valid One,{valid_isbn13()},A,,,"))
        batch = services.run_preview(uploaded_file=upload, staff_user=None)
        with (
            patch("apps.imports.services.parse_and_validate", side_effect=ServiceError("boom")),
            self.assertRaises(ServiceError),
        ):
            services.run_commit(batch_id=batch.pk, staff_user=None)
        batch.refresh_from_db()
        self.assertEqual(batch.status, ImportBatch.Status.FAILED)
        self.assertFalse(Book.objects.filter(title="Valid One").exists())

    def test_failed_rows_are_never_imported(self):
        isbn = valid_isbn13()
        upload = self._upload(
            csv_bytes(
                f"Good Book,{isbn},A,,,2019,1",
                "Bad Book,123,B,,,3000,1",
            )
        )
        batch = services.run_preview(uploaded_file=upload, staff_user=None)
        batch = services.run_commit(batch_id=batch.pk, staff_user=None)
        self.assertTrue(Book.objects.filter(title="Good Book").exists())
        self.assertFalse(Book.objects.filter(title="Bad Book").exists())
        self.assertEqual(batch.summary["created"], 1)
        self.assertEqual(len(batch.summary["row_errors"]), 1)

    def test_double_commit_rejected(self):
        upload = self._upload(csv_bytes(f"Once Book,{valid_isbn13()},A,,,"))
        batch = services.run_preview(uploaded_file=upload, staff_user=None)
        services.run_commit(batch_id=batch.pk, staff_user=None)
        with self.assertRaises(ServiceError):
            services.run_commit(batch_id=batch.pk, staff_user=None)


class ImportViewTests(TestCase):
    def test_member_cannot_access_imports(self):
        self.client.force_login(User.objects.create_user("plain", password="pass-12345678"))
        response = self.client.get(reverse("import-home"))
        self.assertEqual(response.status_code, 403)

    def test_anonymous_redirected(self):
        response = self.client.get(reverse("import-home"))
        self.assertEqual(response.status_code, 302)

    def test_staff_upload_preview_commit_flow(self):
        staff_user = make_staff_user()
        self.client.force_login(staff_user)
        isbn = valid_isbn13()
        upload = FakeUpload("batch.csv", csv_bytes(f"View Imported,{isbn},A,,,2019,1"))
        response = self.client.post(reverse("import-home"), data={"file": upload}, follow=True)
        self.assertContains(response, "Preview ready")
        batch = ImportBatch.objects.order_by("-pk").first()
        self.assertEqual(batch.status, ImportBatch.Status.PREVIEWED)
        response = self.client.post(reverse("import-commit", kwargs={"pk": batch.pk}), follow=True)
        self.assertContains(response, "committed")
        self.assertTrue(Book.objects.filter(title="View Imported").exists())

    def test_non_csv_extension_rejected(self):
        staff_user = make_staff_user()
        self.client.force_login(staff_user)
        upload = FakeUpload("books.txt", csv_bytes("Book,,,,,,"))
        response = self.client.post(reverse("import-home"), data={"file": upload}, follow=True)
        self.assertContains(response, ".csv")
