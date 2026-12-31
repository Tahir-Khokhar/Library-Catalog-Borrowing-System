"""Catalog model constraints and service-layer behaviour."""

from django.db import IntegrityError
from django.test import TestCase

from apps.catalog import services
from apps.catalog.models import Book, BookCopy, CopyStatus
from core.exceptions import ServiceError
from tests.helpers import make_book, make_copy, valid_isbn13


class BookServiceTests(TestCase):
    def test_create_book_derives_isbn10(self):
        book = make_book(isbn_13="9780306406157")
        self.assertEqual(book.isbn_10, "0306406152")

    def test_duplicate_isbn13_rejected(self):
        make_book(isbn_13="9780306406157")
        with self.assertRaises(ServiceError):
            make_book(isbn_13="9780306406157")

    def test_duplicate_isbn10_rejected_via_13(self):
        # Creating with the ISBN-10 of an existing ISBN-13 book collides.
        make_book(isbn_13="9780306406157")
        with self.assertRaises(ServiceError):
            services.create_book(title="Other", isbn_10="0306406152")

    def test_mismatched_isbn_pair_rejected(self):
        with self.assertRaises(ServiceError):
            services.create_book(
                title="Mismatch", isbn_10="0306406152", isbn_13="9780975229804"
            )

    def test_books_without_isbn_allowed_and_dont_collide(self):
        a = services.create_book(title="No ISBN A")
        b = services.create_book(title="No ISBN B")
        self.assertIsNone(a.isbn_13)
        self.assertIsNone(b.isbn_13)

    def test_create_copy_numbers_sequential(self):
        book = make_book(copies=3)
        self.assertEqual([c.copy_number for c in book.copies.all()], [1, 2, 3])

    def test_copy_barcode_unique_and_prefixed(self):
        book = make_book(copies=2)
        codes = [c.barcode for c in book.copies.all()]
        self.assertEqual(len(set(codes)), 2)
        self.assertTrue(all(code.startswith("LIB-") for code in codes))

    def test_archive_and_restore(self):
        book = make_book()
        services.archive_book(book)
        self.assertTrue(Book.objects.get(pk=book.pk).is_archived)
        services.restore_book(book)
        self.assertFalse(Book.objects.get(pk=book.pk).is_archived)

    def test_archived_excluded_from_live_manager(self):
        book = make_book()
        services.archive_book(book)
        self.assertNotIn(book, list(Book.objects.live()))


class CopyStatusRulesTests(TestCase):
    def test_staff_cannot_hand_set_circulation_states(self):
        book = make_book(copies=1)
        copy = book.copies.first()
        for status in (CopyStatus.AVAILABLE, CopyStatus.ON_LOAN, CopyStatus.RESERVED):
            with self.assertRaises(ServiceError):
                services.set_copy_status(copy, status)

    def test_lost_and_maintenance_allowed(self):
        copy = make_copy(make_book())
        services.set_copy_status(copy, CopyStatus.LOST)
        copy.refresh_from_db()
        self.assertEqual(copy.status, CopyStatus.LOST)

    def test_on_loan_copy_cannot_go_maintenance(self):
        copy = make_copy(make_book())
        copy.status = CopyStatus.ON_LOAN
        copy.save(update_fields=["status"])
        with self.assertRaises(ServiceError):
            services.set_copy_status(copy, CopyStatus.MAINTENANCE)


class ConstraintTests(TestCase):
    def test_db_rejects_duplicate_isbn(self):
        isbn = valid_isbn13()
        make_book(isbn_13=isbn)
        with self.assertRaises(IntegrityError):
            Book.objects.create(title="Direct insert", isbn_13=isbn)

    def test_db_rejects_invalid_status(self):
        copy = make_copy(make_book())
        with self.assertRaises(IntegrityError):
            BookCopy.objects.filter(pk=copy.pk).update(status="bananas")

    def test_db_rejects_publication_year_out_of_range(self):
        with self.assertRaises(IntegrityError):
            Book.objects.create(title="Too old", publication_year=1000)
