"""Catalog domain services: book/copy lifecycle with ISBN integrity."""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max

from apps.audit.services import (
    BOOK_ARCHIVED,
    BOOK_CREATED,
    BOOK_RESTORED,
    BOOK_UPDATED,
    COPY_CREATED,
    COPY_STATUS_CHANGED,
    record_audit,
)
from apps.catalog.isbn import (
    isbn10_to_isbn13,
    isbn13_to_isbn10,
)
from apps.catalog.isbn import (
    normalize as normalize_isbn,
)
from apps.catalog.models import (
    Author,
    Book,
    BookCopy,
    Category,
    CopyCondition,
    CopyStatus,
    Publisher,
    validate_book_isbns,
)
from core.exceptions import ServiceError

MAX_COPIES_PER_BOOK = 999


def _clean_name(value: str | None, max_length: int) -> str | None:
    value = (value or "").strip()
    return value[:max_length] or None


def get_or_create_author(name: str | None) -> Author | None:
    name = _clean_name(name, 200)
    if not name:
        return None
    author, _ = Author.objects.get_or_create(name=name)
    return author


def get_or_create_publisher(name: str | None) -> Publisher | None:
    name = _clean_name(name, 200)
    if not name:
        return None
    publisher, _ = Publisher.objects.get_or_create(name=name)
    return publisher


def get_or_create_category(name: str | None) -> Category | None:
    name = _clean_name(name, 100)
    if not name:
        return None
    category, _ = Category.objects.get_or_create(name=name)
    return category


def _split_names(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(";") if part.strip()]


def _validate_and_complete_isbns(
    isbn_10: str | None, isbn_13: str | None
) -> tuple[str | None, str | None]:
    """Validate the ISBN pair and derive the missing counterpart.

    Any validation problem raises :class:`ServiceError` with a user-safe
    message (django ValidationError from the model validator is translated,
    so callers never see raw form machinery).
    """
    isbn_10 = normalize_isbn(isbn_10) or None
    isbn_13 = normalize_isbn(isbn_13) or None
    try:
        validate_book_isbns(isbn_10=isbn_10, isbn_13=isbn_13)
    except ValidationError as exc:
        messages = []
        if hasattr(exc, "message_dict"):
            for field_messages in exc.message_dict.values():
                messages.extend(field_messages)
        else:
            messages = list(exc.messages)
        raise ServiceError("; ".join(messages), code="isbn") from exc
    if isbn_10 and not isbn_13:
        isbn_13 = isbn10_to_isbn13(isbn_10)
    elif isbn_13 and not isbn_10:
        isbn_10 = isbn13_to_isbn10(isbn_13)
    return isbn_10, isbn_13


def _assert_isbn_available(isbn_10: str | None, isbn_13: str | None, *, exclude_pk=None) -> None:
    qs = Book.objects.all()
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    if isbn_13 and qs.filter(isbn_13=isbn_13).exists():
        raise ServiceError("A book with this ISBN-13 already exists in the catalog.")
    if isbn_10 and qs.filter(isbn_10=isbn_10).exists():
        raise ServiceError("A book with this ISBN-10 already exists in the catalog.")


@transaction.atomic
def create_book(
    *,
    title: str,
    subtitle: str = "",
    authors: list[str] | None = None,
    publisher: str | None = None,
    categories: list[str] | None = None,
    publication_year: int | None = None,
    summary: str = "",
    cover_url: str = "",
    isbn_10: str | None = None,
    isbn_13: str | None = None,
    openlibrary_edition_id: str = "",
    copies: int = 0,
    condition: str = CopyCondition.GOOD,
    actor=None,
) -> Book:
    """Create a book (with normalised/validated ISBNs) and optional copies."""
    isbn_10, isbn_13 = _validate_and_complete_isbns(isbn_10, isbn_13)
    _assert_isbn_available(isbn_10, isbn_13)

    book = Book.objects.create(
        title=(title or "").strip()[:200],
        subtitle=(subtitle or "").strip()[:200],
        publication_year=publication_year,
        summary=summary or "",
        cover_url=cover_url or "",
        isbn_10=isbn_10,
        isbn_13=isbn_13,
        openlibrary_edition_id=openlibrary_edition_id or "",
    )
    author_objs = [a for a in (get_or_create_author(n) for n in (authors or [])) if a]
    if author_objs:
        book.authors.set(author_objs)
    publisher_obj = get_or_create_publisher(publisher)
    if publisher_obj:
        book.publisher = publisher_obj
        book.save(update_fields=["publisher", "updated_at"])
    category_objs = [c for c in (get_or_create_category(n) for n in (categories or [])) if c]
    if category_objs:
        book.categories.set(category_objs)

    for _ in range(max(0, int(copies or 0))):
        create_copy(book, condition=condition)
    record_audit(action=BOOK_CREATED, actor=actor, obj=book, detail={"copies": copies})
    return book


@transaction.atomic
def update_book(
    book: Book,
    *,
    title: str | None = None,
    subtitle: str | None = None,
    authors: list[str] | None = None,
    publisher: str | None = None,
    categories: list[str] | None = None,
    publication_year: int | None = None,
    summary: str | None = None,
    cover_url: str | None = None,
    isbn_10: str | None = None,
    isbn_13: str | None = None,
    actor=None,
) -> Book:
    """Update book fields. Blank/None optional fields leave existing data intact."""
    isbn_10, isbn_13 = _validate_and_complete_isbns(isbn_10, isbn_13)
    _assert_isbn_available(isbn_10, isbn_13, exclude_pk=book.pk)

    if title is not None:
        book.title = title.strip()[:200]
    if subtitle is not None:
        book.subtitle = subtitle.strip()[:200]
    if publication_year is not None:
        book.publication_year = publication_year
    if summary is not None:
        book.summary = summary
    if cover_url is not None:
        book.cover_url = cover_url[:500]
    if isbn_10 is not None:
        book.isbn_10 = isbn_10
    if isbn_13 is not None:
        book.isbn_13 = isbn_13

    book.full_clean()
    book.save()

    if authors is not None:
        objs = [a for a in (get_or_create_author(n) for n in authors) if a]
        book.authors.set(objs)
    if publisher is not None:
        obj = get_or_create_publisher(publisher)
        book.publisher = obj
        book.save(update_fields=["publisher", "updated_at"])
    if categories is not None:
        objs = [c for c in (get_or_create_category(n) for n in categories) if c]
        book.categories.set(objs)
    book.refresh_from_db()
    record_audit(action=BOOK_UPDATED, actor=actor, obj=book)
    return book


@transaction.atomic
def create_copy(
    book: Book,
    *,
    condition: str = CopyCondition.GOOD,
    notes: str = "",
    actor=None,
) -> BookCopy:
    """Add one physical copy with the next free per-book copy number."""
    next_number = (book.copies.aggregate(n=Max("copy_number"))["n"] or 0) + 1
    if next_number > MAX_COPIES_PER_BOOK:
        raise ServiceError("This book has reached the maximum number of tracked copies.")
    copy = BookCopy(book=book, copy_number=next_number, condition=condition, notes=notes)
    copy.save()
    record_audit(
        action=COPY_CREATED,
        actor=actor,
        obj=copy,
        detail={"book": book.title, "copy_number": next_number},
    )
    return copy


@transaction.atomic
def set_copy_status(copy: BookCopy, status: str, *, actor=None) -> BookCopy:
    """Move a copy into a staff-managed state (lost/maintenance/withdrawn).

    Circulation-managed states (available/on_loan/reserved) cannot be set by
    hand: they change only through issue/return/allocation services, which is
    what keeps the inventory consistent.
    """
    if status not in CopyStatus.values:
        raise ServiceError("Unknown copy status.")
    if status in (CopyStatus.AVAILABLE, CopyStatus.ON_LOAN, CopyStatus.RESERVED):
        raise ServiceError(
            "Availability states change only through circulation actions "
            "(issue, return, reservation allocation)."
        )
    if copy.status == CopyStatus.ON_LOAN:
        raise ServiceError("Return this copy before changing its status.")
    previous = copy.status
    copy.status = status
    copy.full_clean()
    copy.save(update_fields=["status", "updated_at"])
    record_audit(
        action=COPY_STATUS_CHANGED,
        actor=actor,
        obj=copy,
        detail={"from": previous, "to": status},
    )
    return copy


@transaction.atomic
def archive_book(book: Book, *, actor=None) -> Book:
    """Remove a title from the public catalog without destroying history."""
    book.is_archived = True
    book.save(update_fields=["is_archived", "updated_at"])
    record_audit(action=BOOK_ARCHIVED, actor=actor, obj=book)
    return book


@transaction.atomic
def restore_book(book: Book, *, actor=None) -> Book:
    book.is_archived = False
    book.save(update_fields=["is_archived", "updated_at"])
    record_audit(action=BOOK_RESTORED, actor=actor, obj=book)
    return book


def find_book_by_isbn(isbn_10: str | None, isbn_13: str | None) -> Book | None:
    if isbn_13:
        book = Book.objects.filter(isbn_13=isbn_13).first()
        if book:
            return book
    if isbn_10:
        return Book.objects.filter(isbn_10=isbn_10).first()
    return None


# Keep imported symbol referenced for API consumers doing their own IntegrityError handling.
__all__ = [
    "create_book",
    "update_book",
    "create_copy",
    "set_copy_status",
    "archive_book",
    "restore_book",
    "find_book_by_isbn",
    "get_or_create_author",
    "get_or_create_publisher",
    "get_or_create_category",
    "MAX_COPIES_PER_BOOK",
    "IntegrityError",
]


def find_copy_by_barcode(barcode: str) -> BookCopy | None:
    """Resolve a scanned/typed barcode to a physical copy (case-insensitive)."""
    from apps.catalog.models import BookCopy as _BookCopy

    cleaned = (barcode or "").strip().upper()
    if not cleaned:
        return None
    return _BookCopy.objects.select_related("book").filter(barcode__iexact=cleaned).first()
