"""Loans and reservations.

Key database-enforced invariants:
* A physical copy has at most one active loan (conditional unique constraint).
* A member has at most one active reservation per title (conditional unique).
* A returned loan cannot be returned again and return time cannot precede
  issue time (check constraints).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.catalog.models import Book, BookCopy
from apps.members.models import MemberProfile


class Loan(models.Model):
    copy = models.ForeignKey(BookCopy, on_delete=models.PROTECT, related_name="loans")
    member = models.ForeignKey(MemberProfile, on_delete=models.PROTECT, related_name="loans")
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="loans_issued"
    )
    issued_at = models.DateTimeField(default=timezone.now, db_index=True)
    due_on = models.DateField(db_index=True)
    returned_at = models.DateTimeField(null=True, blank=True, db_index=True)
    returned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="loans_returned",
    )
    return_note = models.CharField(max_length=200, blank=True)
    # Number of policy-approved renewals; incremented only by the renewal
    # service. Checked against LibraryPolicy.max_renewals.
    renewals_count = models.PositiveSmallIntegerField(default=0)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-issued_at"]
        indexes = [
            models.Index(fields=["member", "returned_at"]),
            models.Index(fields=["due_on", "returned_at"]),
        ]
        constraints = [
            # The single most important inventory invariant.
            models.UniqueConstraint(
                fields=["copy"],
                condition=Q(returned_at__isnull=True),
                name="circulation_one_active_loan_per_copy",
            ),
            models.CheckConstraint(
                check=Q(returned_at__isnull=True) | Q(returned_at__gte=models.F("issued_at")),
                name="circulation_return_not_before_issue",
            ),
            models.CheckConstraint(
                check=Q(renewals_count__gte=0) & Q(renewals_count__lte=10),
                name="circulation_renewals_count_range",
            ),
        ]

    def __str__(self) -> str:
        state = "returned" if self.returned_at else f"due {self.due_on}"
        return f"{self.copy} → {self.member} ({state})"

    @property
    def is_active(self) -> bool:
        return self.returned_at is None

    @property
    def is_overdue(self) -> bool:
        """Overdue only while the loan is active and the due date has passed.

        Timezone-aware: uses the effective local date, so DST boundaries behave.
        """
        return self.is_active and timezone.localdate() > self.due_on

    @property
    def days_overdue(self) -> int:
        """Whole days between the due date and the effective date (return date
        for closed loans, today for active ones). 0 when not overdue."""
        reference = (
            timezone.localdate(self.returned_at) if self.returned_at else timezone.localdate()
        )
        if reference <= self.due_on:
            return 0
        return (reference - self.due_on).days


class ReservationStatus(models.TextChoices):
    WAITING = "waiting", "Waiting"
    READY = "ready", "Ready for pickup"
    FULFILLED = "fulfilled", "Fulfilled"
    CANCELLED = "cancelled", "Cancelled"
    EXPIRED = "expired", "Expired (not collected)"


class Reservation(models.Model):
    """A member's place in the FIFO queue for a title."""

    book = models.ForeignKey(Book, on_delete=models.PROTECT, related_name="reservations")
    member = models.ForeignKey(MemberProfile, on_delete=models.PROTECT, related_name="reservations")
    status = models.CharField(
        max_length=16,
        choices=ReservationStatus.choices,
        default=ReservationStatus.WAITING,
        db_index=True,
    )
    ready_at = models.DateTimeField(null=True, blank=True)
    pickup_deadline = models.DateTimeField(null=True, blank=True)
    fulfilled_loan = models.ForeignKey(
        "circulation.Loan", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    fulfilled_copy = models.ForeignKey(
        BookCopy, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.CharField(max_length=200, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # FIFO: creation timestamp with the surrogate id as a stable tie-breaker.
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["book", "status"]),
            models.Index(fields=["member", "status"]),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["book", "member"],
                condition=Q(status__in=[ReservationStatus.WAITING, ReservationStatus.READY]),
                name="circulation_unique_active_reservation",
            ),
            models.CheckConstraint(
                check=Q(status__in=ReservationStatus.values),
                name="circulation_reservation_status_valid",
            ),
            # A READY reservation must carry its pickup window.
            models.CheckConstraint(
                check=(
                    Q(status=ReservationStatus.READY)
                    & Q(ready_at__isnull=False)
                    & Q(pickup_deadline__isnull=False)
                )
                | ~Q(status=ReservationStatus.READY),
                name="circulation_ready_has_pickup_window",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.book.title} — {self.member} ({self.get_status_display()})"

    @property
    def queue_position(self) -> int | None:
        """1-based position among WAITING reservations for the same title."""
        if self.status != ReservationStatus.WAITING:
            return None
        ahead = Reservation.objects.filter(book=self.book, status=ReservationStatus.WAITING).filter(
            Q(created_at__lt=self.created_at) | Q(created_at=self.created_at, id__lt=self.id)
        )
        return ahead.count() + 1

    @property
    def is_active(self) -> bool:
        return self.status in {ReservationStatus.WAITING, ReservationStatus.READY}

    @property
    def is_pickup_overdue(self) -> bool:
        return (
            self.status == ReservationStatus.READY
            and self.pickup_deadline is not None
            and timezone.now() > self.pickup_deadline
        )
