"""Catalog view tests: public access, permissions, lookup, archival, copies."""

from unittest.mock import patch

from django.test import TestCase
from django.urls import reverse

from apps.catalog.models import Book, BookCopy
from tests.helpers import make_book, make_copy, make_staff_user, make_user


class CatalogPublicAccessTests(TestCase):
    def test_home_lists_books(self):
        book = make_book(copies=1)
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, book.title)

    def test_archived_hidden_from_public(self):
        book = make_book()
        from apps.catalog import services

        services.archive_book(book)
        self.assertNotContains(self.client.get(reverse("home")), book.title)
        # Detail page also hidden for anonymous users.
        response = self.client.get(reverse("book-detail", kwargs={"pk": book.pk}))
        self.assertEqual(response.status_code, 404)

    def test_archived_visible_to_staff(self):
        staff = make_staff_user()
        book = make_book()
        from apps.catalog import services

        services.archive_book(book)
        self.client.force_login(staff)
        response = self.client.get(reverse("home"), data={"archived": "1"})
        self.assertContains(response, book.title)
        self.assertEqual(
            self.client.get(reverse("book-detail", kwargs={"pk": book.pk})).status_code, 200
        )

    def test_search_and_availability_filter(self):
        findable = make_book(title="Unusual Widget Handbook", copies=1)
        make_book(title="Something Else", copies=0)
        response = self.client.get(reverse("home"), data={"q": "widget"})
        self.assertContains(response, findable.title)
        response = self.client.get(reverse("home"), data={"available": "1"})
        self.assertContains(response, findable.title)

    def test_pagination_bounds(self):
        for _ in range(25):
            make_book(copies=0)
        response = self.client.get(reverse("home"), data={"page": 2})
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("home"), data={"page": 999})
        self.assertEqual(response.status_code, 404)


class CatalogPermissionTests(TestCase):
    def test_anonymous_cannot_add_book(self):
        response = self.client.get(reverse("book-lookup"))
        self.assertEqual(response.status_code, 302)  # redirected to login

    def test_member_cannot_add_book(self):
        member_user = make_user()
        self.client.force_login(member_user)
        response = self.client.get(reverse("book-lookup"))
        self.assertEqual(response.status_code, 403)

    def test_staff_can_add_book(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        response = self.client.get(reverse("book-lookup"))
        self.assertEqual(response.status_code, 200)

    def test_member_cannot_archive(self):
        member_user = make_user()
        book = make_book()
        self.client.force_login(member_user)
        response = self.client.post(reverse("book-archive", kwargs={"pk": book.pk}))
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Book.objects.get(pk=book.pk).is_archived)

    def test_archive_is_post_only(self):
        staff = make_staff_user()
        book = make_book()
        self.client.force_login(staff)
        response = self.client.get(reverse("book-archive", kwargs={"pk": book.pk}))
        self.assertEqual(response.status_code, 405)


class BookFormTests(TestCase):
    def test_staff_can_create_book_with_copies(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        data = {
            "title": "Created via form",
            "isbn_13": "9780306406157",
            "authors": "Form Author",
            "publisher_name": "Form Press",
            "categories": "Fiction; Drama",
            "publication_year": "1999",
            "initial_copies": "3",
            "summary": "",
            "cover_url": "",
            "subtitle": "",
            "isbn_10": "",
        }
        response = self.client.post(reverse("book-lookup"), data)
        book = Book.objects.get(title="Created via form")
        self.assertRedirects(response, reverse("book-detail", kwargs={"pk": book.pk}))
        self.assertEqual(book.copies.count(), 3)
        self.assertEqual(book.isbn_10, "0306406152")
        self.assertEqual(book.authors.first().name, "Form Author")

    def test_form_rejects_bad_isbn(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        response = self.client.post(
            reverse("book-lookup"),
            data={"title": "Bad ISBN", "isbn_13": "9780306406150", "initial_copies": "0"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "checksum")

    def test_form_rejects_duplicate_isbn(self):
        make_book(isbn_13="9780306406157")
        staff = make_staff_user()
        self.client.force_login(staff)
        response = self.client.post(
            reverse("book-lookup"),
            data={"title": "Duplicate", "isbn_13": "9780306406157", "initial_copies": "0"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "already exists")


class LookupPrefillTests(TestCase):
    def test_lookup_prefills_from_openlibrary(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        with patch("apps.catalog.views.lookup_book_by_isbn") as lookup:
            lookup.return_value = {
                "found": True,
                "title": "Fetched Title",
                "authors": ["Fetched Author"],
                "publisher": "Fetched Press",
                "publication_year": 2001,
                "isbn13": "9780306406157",
                "isbn10": "0306406152",
                "source": "openlibrary",
            }
            response = self.client.get(reverse("book-lookup"), data={"isbn": "9780306406157"})
        self.assertContains(response, "Fetched Title")
        self.assertContains(response, "Fetched Author")

    def test_lookup_failure_shows_friendly_error(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        from core.exceptions import ExternalServiceError

        with patch("apps.catalog.views.lookup_book_by_isbn") as lookup:
            lookup.side_effect = ExternalServiceError("unreachable")
            response = self.client.get(reverse("book-lookup"), data={"isbn": "9780306406157"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "currently unavailable")


class CopyManagementTests(TestCase):
    def test_staff_can_add_copy(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        self.client.force_login(staff)
        self.client.post(
            reverse("book-copies-add", kwargs={"pk": book.pk}),
            data={"condition": "new", "notes": "donated"},
        )
        self.assertEqual(book.copies.count(), 2)
        self.assertEqual(book.copies.order_by("copy_number").last().copy_number, 2)

    def test_add_copy_invalid_form_shows_error(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        self.client.force_login(staff)
        response = self.client.post(
            reverse("book-copies-add", kwargs={"pk": book.pk}),
            data={"condition": "not-a-condition", "notes": ""},
            follow=True,
        )
        self.assertContains(response, "Could not add the copy")
        self.assertEqual(book.copies.count(), 1)

    def test_member_cannot_add_copy(self):
        make_staff_user()
        book = make_book(copies=1)
        member_user = make_user()
        self.client.force_login(member_user)
        response = self.client.post(
            reverse("book-copies-add", kwargs={"pk": book.pk}),
            data={"condition": "new", "notes": ""},
        )
        self.assertEqual(response.status_code, 403)
        self.assertEqual(book.copies.count(), 1)

    def test_copy_status_change_to_lost(self):
        staff = make_staff_user()
        copy = make_copy(make_book())
        self.client.force_login(staff)
        self.client.post(reverse("copy-status", kwargs={"pk": copy.pk}), data={"status": "lost"})
        self.assertEqual(BookCopy.objects.get(pk=copy.pk).status, "lost")

    def test_copy_status_invalid_choice_rejected(self):
        staff = make_staff_user()
        copy = make_copy(make_book())
        self.client.force_login(staff)
        response = self.client.post(
            reverse("copy-status", kwargs={"pk": copy.pk}),
            data={"status": "available"},
            follow=True,
        )
        self.assertContains(response, "Invalid status change")
        self.assertEqual(BookCopy.objects.get(pk=copy.pk).status, "available")


class BookUpdateTests(TestCase):
    def test_staff_can_edit_book(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        self.client.force_login(staff)
        response = self.client.get(reverse("book-edit", kwargs={"pk": book.pk}))
        self.assertContains(response, book.title)
        response = self.client.post(
            reverse("book-edit", kwargs={"pk": book.pk}),
            data={
                "title": "Renamed Title",
                "subtitle": "",
                "isbn_13": book.isbn_13,
                "isbn_10": book.isbn_10,
                "authors": "Updated Author",
                "publisher_name": "Updated Press",
                "categories": "Updated",
                "publication_year": "2001",
                "summary": "Updated summary",
                "cover_url": "",
                "initial_copies": "",
            },
            follow=True,
        )
        book.refresh_from_db()
        self.assertEqual(book.title, "Renamed Title")
        self.assertEqual(book.authors.first().name, "Updated Author")
        self.assertContains(response, "Book details were saved.")

    def test_member_cannot_edit_book(self):
        self.client.force_login(make_user())
        book = make_book()
        response = self.client.get(reverse("book-edit", kwargs={"pk": book.pk}))
        self.assertEqual(response.status_code, 403)

    def test_restore_archived_book_via_view(self):
        staff = make_staff_user()
        book = make_book()
        from apps.catalog import services

        services.archive_book(book)
        self.client.force_login(staff)
        response = self.client.post(reverse("book-archive", kwargs={"pk": book.pk}), follow=True)
        book.refresh_from_db()
        self.assertFalse(book.is_archived)
        self.assertContains(response, "restored")
