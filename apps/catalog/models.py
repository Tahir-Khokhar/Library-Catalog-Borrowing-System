"""Catalog domain models: books, physical copies, authors, publishers, categories."""

from __future__ import annotations

import secrets
import uuid

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Count, Q

from apps.catalog.isbn import normalize as normalize_isbn


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Author(TimeStampedModel):
    name = models.CharField(max_length=200, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Publisher(TimeStampedModel):
    name = models.CharField(max_length=200, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Category(TimeStampedModel):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class CopyStatus(models.TextChoices):
    AVAILABLE = "available", "Available"
    ON_LOAN = "on_loan", "On loan"
    RESERVED = "reserved", "Reserved (held for pickup)"
    LOST = "lost", "Lost"
    MAINTENANCE = "maintenance", "Under maintenance"
    WITHDRAWN = "withdrawn", "Withdrawn"


class CopyCondition(models.TextChoices):
    NEW = "new", "New"
    GOOD = "good", "Good"
    FAIR = "fair", "Fair"
    WORN = "worn", "Worn"
    DAMAGED = "damaged", "Damaged"


class BookQuerySet(models.QuerySet):
    """Query helpers used by list views to keep queries bounded and correct."""

    def live(self) -> "BookQuerySet":
        """Books visible in the public catalog (archives excluded)."""
        return self.filter(is_archived=False)

    def with_related(self) -> "BookQuerySet":
        return self.select_related("publisher").prefetch_related("authors", "categories")

    def with_availability(self) -> "BookQuerySet":
        """Annotate copy counts so lists never trigger N+1 queries."""
        return self.annotate(
            available_copies=Count(
                "copies", filter=Q(copies__status=CopyStatus.AVAILABLE), distinct=True
            ),
            total_copies=Count("copies", distinct=True),
        )


class Book(TimeStampedModel):
    """A title in the catalog. Physical items are separate :class:`BookCopy` rows."""

    class Meta:
        ordering = ["title"]
        indexes = [
            models.Index(fields=["title"]),
            models.Index(fields=["is_archived"]),
        ]
        constraints = [
            models.CheckConstraint(
                check=Q(publication_year__isnull=True)
                | (Q(publication_year__gte=1400) & Q(publication_year__lte=2100)),
                name="catalog_book_publication_year_range",
            ),
        ]

    title = models.CharField(max_length=200, db_index=True)
    subtitle = models.CharField(max_length=200, blank=True)
    authors = models.ManyToManyField(Author, blank=True, related_name="books")
    publisher = models.ForeignKey(
        Publisher, null=True, blank=True, on_delete=models.SET_NULL, related_name="books"
    )
    categories = models.ManyToManyField(Category, blank=True, related_name="books")

    # ISBNs are stored normalised (digits only). NULL when unknown -- multiple
    # NULLs are permitted by the unique constraints. Format is enforced by
    # validators/checksum at the service boundary; uniqueness at the database.
    isbn_10 = models.CharField(max_length=13, null=True, blank=True, unique=True)
    isbn_13 = models.CharField(max_length=17, null=True, blank=True, unique=True, db_index=True)

    publication_year = models.PositiveSmallIntegerField(null=True, blank=True)
    summary = models.TextField(blank=True)
    cover_url = models.URLField(max_length=500, blank=True)
    openlibrary_edition_id = models.CharField(max_length=32, blank=True)

    is_archived = models.BooleanField(default=False, db_index=True)

    # Non-authoritative statistic, maintained with F() expressions. Availability
    # is NEVER derived from this -- it is computed from copy states.
    borrow_count = models.PositiveIntegerField(default=0)

    objects = BookQuerySet.as_manager()

    def __str__(self) -> str:
        isbn = self.isbn_13 or self.isbn_10 or "no ISBN"
        return f"{self.title} ({isbn})"

    def clean(self):
        # Guard against forms saving empty strings into nullable unique fields
        # (empty string would collide across rows).
        if not self.isbn_10:
            self.isbn_10 = None
        if not self.isbn_13:
            self.isbn_13 = None

    @property
    def display_isbn(self) -> str:
        return self.isbn_13 or self.isbn_10 or ""


class BookCopy(TimeStampedModel):
    """One physical copy of a :class:`Book`. Circulation targets copies, not titles."""

    book = models.ForeignKey(Book, on_delete=models.PROTECT, related_name="copies")
    copy_number = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1), MaxValueValidator(999)]
    )
    barcode = models.CharField(max_length=32, unique=True, editable=False)
    condition = models.CharField(
        max_length=16, choices=CopyCondition.choices, default=CopyCondition.GOOD
    )
    status = models.CharField(
        max_length=16, choices=CopyStatus.choices, default=CopyStatus.AVAILABLE, db_index=True
    )
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["book", "copy_number"]
        constraints = [
            models.UniqueConstraint(
                fields=["book", "copy_number"], name="catalog_unique_copy_number_per_book"
            ),
            models.CheckConstraint(
                check=Q(status__in=CopyStatus.values), name="catalog_copy_status_valid"
            ),
            models.CheckConstraint(
                check=Q(copy_number__gte=1) & Q(copy_number__lte=999),
                name="catalog_copy_number_range",
            ),
        ]
        indexes = [
            models.Index(fields=["book", "status"]),
        ]

    def __str__(self) -> str:
        return f"{self.book.title} — copy #{self.copy_number} ({self.get_status_display()})"

    @staticmethod
    def generate_barcode() -> str:
        """Non-guessable barcode: ``LIB-`` + 12 unambiguous uppercase chars."""
        alphabet = "0123456789ABCDEFGHJKMNPQRSTUVWXYZ"
        return "LIB-" + "".join(secrets.choice(alphabet) for _ in range(12))

    def save(self, *args, **kwargs):
        if not self.barcode:
            # uuid4-backed; collision is astronomically unlikely but the unique
            # constraint remains the real guarantee.
            for _ in range(5):
                candidate = self.generate_barcode()
                if not BookCopy.objects.filter(barcode=candidate).exists():
                    self.barcode = candidate
                    break
            else:  # pragma: no cover - defensive
                self.barcode = "LIB-" + uuid.uuid4().hex[:12].upper()
        self.full_clean(exclude=["barcode"])
        super().save(*args, **kwargs)

    def is_issuable(self) -> bool:
        """A copy may only leave the building from the AVAILABLE state."""
        return self.status == CopyStatus.AVAILABLE


def validate_book_isbns(*, isbn_10: str | None, isbn_13: str | None) -> None:
    """Validate stored ISBN format/consistency before a Book is written.

    Called from the service layer; normalises in place. Raises ValidationError
    with user-safe messages.
    """
    from apps.catalog.isbn import parse, is_valid_isbn10, is_valid_isbn13

    isbn_10 = normalize_isbn(isbn_10) or None
    isbn_13 = normalize_isbn(isbn_13) or None

    if isbn_10 and not is_valid_isbn10(isbn_10):
        raise ValidationError({"isbn_10": "Invalid ISBN-10 (checksum failed)."})
    if isbn_13 and not is_valid_isbn13(isbn_13):
        raise ValidationError({"isbn_13": "Invalid ISBN-13 (checksum failed)."})

    if isbn_10 and isbn_13:
        try:
            pair = parse(isbn_10)
        except Exception:  # pragma: no cover - both already validated above
            raise ValidationError({"isbn_10": "Invalid ISBN-10."})
        if pair["isbn13"] != isbn_13:
            raise ValidationError(
                "The supplied ISBN-10 and ISBN-13 refer to different ISBNs."
            )
