"""Fines, payments and library policy.

Ledger rules:
* :class:`Payment` rows are append-only audit records. Corrections are made by
  adding a *reversal* row that references the original payment -- payments are
  never edited or deleted.
* Amounts are positive ``Decimal`` values; the outstanding balance is derived
  from the ledger (payments minus reversals), never from a mutable counter.
* Duplicate submissions are neutralised by a unique ``submission_token``.
"""

from __future__ import annotations

from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q, Sum
from django.utils import timezone

from apps.circulation.models import Loan


class LibraryPolicy(models.Model):
    """Configurable borrowing/fine rules. Exactly one row may be active.

    The seeded defaults are SAMPLE VALUES chosen for development; they are not
    a real-world policy and must be edited by an authorised administrator
    before production use.
    """

    name = models.CharField(max_length=100, default="Default policy")
    is_active = models.BooleanField(default=True)

    loan_days = models.PositiveSmallIntegerField(
        default=21, help_text="SAMPLE VALUE. Loan duration in days."
    )
    grace_days = models.PositiveSmallIntegerField(
        default=3, help_text="SAMPLE VALUE. Days after the due date before a fine accrues."
    )
    fine_per_day = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.50"),
        help_text="SAMPLE VALUE. Fine per overdue day, in the policy currency.",
    )
    currency = models.CharField(max_length=3, default="USD")
    max_active_loans = models.PositiveSmallIntegerField(
        default=5, help_text="SAMPLE VALUE. Maximum simultaneous active loans per member."
    )
    reservation_hold_days = models.PositiveSmallIntegerField(
        default=7,
        help_text="SAMPLE VALUE. Days a reserved copy is held for pickup before expiring.",
    )
    max_renewals = models.PositiveSmallIntegerField(
        default=2,
        help_text="SAMPLE VALUE. Maximum policy-approved renewals per loan.",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-is_active", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["is_active"],
                condition=Q(is_active=True),
                name="finance_one_active_policy",
            ),
            models.CheckConstraint(check=Q(loan_days__gte=1), name="finance_loan_days_positive"),
            models.CheckConstraint(
                check=Q(grace_days__gte=0), name="finance_grace_days_non_negative"
            ),
            models.CheckConstraint(
                check=Q(fine_per_day__gt=0), name="finance_fine_per_day_positive"
            ),
            models.CheckConstraint(
                check=Q(max_active_loans__gte=1), name="finance_max_active_loans_positive"
            ),
            models.CheckConstraint(
                check=Q(reservation_hold_days__gte=1), name="finance_hold_days_positive"
            ),
            models.CheckConstraint(
                check=Q(max_renewals__lte=10), name="finance_max_renewals_range"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.name} ({'active' if self.is_active else 'inactive'})"


class FineStatus(models.TextChoices):
    OUTSTANDING = "outstanding", "Outstanding"
    PARTIALLY_PAID = "partially_paid", "Partially paid"
    PAID = "paid", "Paid"
    VOIDED = "voided", "Voided"


class Fine(models.Model):
    """The assessed overdue charge for one loan."""

    loan = models.OneToOneField(Loan, on_delete=models.PROTECT, related_name="fine")
    amount = models.DecimalField(max_digits=8, decimal_places=2)
    days_overdue = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(
        max_length=16, choices=FineStatus.choices, default=FineStatus.OUTSTANDING, db_index=True
    )
    assessed_at = models.DateTimeField(default=timezone.now)
    assessed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="fines_assessed",
    )
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="fines_voided",
    )
    void_reason = models.CharField(max_length=200, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-assessed_at"]
        constraints = [
            models.CheckConstraint(check=Q(amount__gt=0), name="finance_fine_amount_positive"),
            models.CheckConstraint(
                check=Q(status__in=FineStatus.values), name="finance_fine_status_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"Fine {self.amount} — loan #{self.loan_id}"

    # -- ledger-derived balances --------------------------------------------
    def paid_amount(self) -> Decimal:
        agg = self.payments.aggregate(
            paid=Sum("amount", filter=Q(is_reversal=False)),
            reversed_amount=Sum("amount", filter=Q(is_reversal=True)),
        )
        return (agg["paid"] or Decimal("0")) - (agg["reversed_amount"] or Decimal("0"))

    def outstanding_amount(self) -> Decimal:
        if self.status == FineStatus.VOIDED:
            return Decimal("0")
        return max(Decimal("0"), self.amount - self.paid_amount())


class PaymentMethod(models.TextChoices):
    CASH = "cash", "Cash"
    CARD = "card", "Card"
    ONLINE = "online", "Online"
    OTHER = "other", "Other"


class Payment(models.Model):
    """An append-only payment (or reversal) applied against a fine."""

    fine = models.ForeignKey(Fine, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(max_digits=8, decimal_places=2)
    method = models.CharField(
        max_length=16, choices=PaymentMethod.choices, default=PaymentMethod.CASH
    )
    reference = models.CharField(max_length=100, blank=True)
    # Idempotency: the payment form embeds a UUID; a double submit resolves to
    # the same row instead of charging twice.
    submission_token = models.UUIDField(null=True, blank=True, unique=True, editable=False)
    is_reversal = models.BooleanField(default=False, editable=False)
    reverses = models.OneToOneField(
        "self", null=True, blank=True, on_delete=models.PROTECT, related_name="reversal_entry"
    )
    reason = models.CharField(max_length=200, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="payments_recorded"
    )

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(check=Q(amount__gt=0), name="finance_payment_amount_positive"),
            # Reversals must point at a payment; plain payments must not.
            models.CheckConstraint(
                check=(Q(is_reversal=False, reverses__isnull=True))
                | (Q(is_reversal=True, reverses__isnull=False)),
                name="finance_reversal_consistency",
            ),
        ]

    def __str__(self) -> str:
        kind = "Reversal of " if self.is_reversal else ""
        return f"{kind}{self.amount} for fine #{self.fine_id}"

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)
