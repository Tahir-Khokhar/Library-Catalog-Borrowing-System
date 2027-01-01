"""Finance services: policy resolution, fine assessment, payment ledger."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.audit.services import (
    FINE_ASSESSED,
    FINE_UPDATED,
    FINE_VOIDED,
    PAYMENT_RECORDED,
    PAYMENT_REVERSED,
    record_audit,
)
from apps.circulation.models import Loan
from apps.finance.models import Fine, FineStatus, LibraryPolicy, Payment
from apps.notifications.services import send_fine_notice
from core.db_locks import lock_row, retry_on_sqlite_lock
from core.exceptions import ServiceError

TWO_PLACES = Decimal("0.01")


def get_active_policy() -> LibraryPolicy:
    """Return the single active policy, self-healing a missing default row."""
    policy = LibraryPolicy.objects.filter(is_active=True).first()
    if policy is None:
        try:
            with transaction.atomic():
                policy = LibraryPolicy.objects.create(is_active=True)
        except IntegrityError:
            policy = LibraryPolicy.objects.filter(is_active=True).first()
    return policy


def compute_fine_amount(*, due_on, as_of_date, policy: LibraryPolicy) -> tuple[int, Decimal]:
    """Overdue days (past the grace period) and the fine amount at ``as_of_date``.

    Pure date arithmetic on timezone-aware-derived local dates; returns
    ``(0, Decimal("0"))`` inside the grace window.
    """
    days_late = (as_of_date - due_on).days
    chargeable = days_late - policy.grace_days
    if chargeable <= 0:
        return 0, Decimal("0")
    amount = (Decimal(chargeable) * policy.fine_per_day).quantize(TWO_PLACES)
    return chargeable, amount


@retry_on_sqlite_lock()
@transaction.atomic
def assess_fine_for_loan(*, loan: Loan, as_of_date=None, assessed_by=None) -> Fine | None:
    """Create or (re-)assess the fine for one loan.

    Semantics:
    * No charge inside the grace period.
    * The first assessment freezes the record; later assessments may only
      *increase* the amount and only while no payments exist -- payment
      history is never retroactively invalidated.
    * Fines that are paid/voided or partially paid are never auto-modified.
    """
    policy = get_active_policy()
    as_of = as_of_date or timezone.localdate()
    days, amount = compute_fine_amount(due_on=loan.due_on, as_of_date=as_of, policy=policy)
    if days <= 0 or amount <= 0:
        return None

    fine = Fine.objects.filter(loan=loan).first()
    if fine is None:
        fine = Fine.objects.create(
            loan=loan,
            amount=amount,
            days_overdue=days,
            assessed_by=assessed_by,
            assessed_at=timezone.now(),
        )
        record_audit(
            action=FINE_ASSESSED,
            actor=assessed_by,
            obj=fine,
            detail={"amount": str(amount), "days_overdue": days},
        )
        # Notify the member once the assessing transaction commits.
        transaction.on_commit(lambda pk=fine.pk: send_fine_notice(pk))
        return fine
    if fine.status in (FineStatus.PAID, FineStatus.VOIDED, FineStatus.PARTIALLY_PAID):
        return fine
    if amount > fine.amount:
        fine.amount = amount
        fine.days_overdue = max(fine.days_overdue, days)
        fine.assessed_at = timezone.now()
        fine.assessed_by = assessed_by or fine.assessed_by
        fine.save(
            update_fields=["amount", "days_overdue", "assessed_at", "assessed_by", "updated_at"]
        )
        record_audit(
            action=FINE_UPDATED,
            actor=assessed_by,
            obj=fine,
            detail={"amount": str(amount), "days_overdue": days},
        )
    return fine


def assess_overdue_fines(*, as_of_date=None, assessed_by=None) -> list[Fine]:
    """Batch-assess fines for every active overdue loan. Command/admin entry point."""
    results: list[Fine] = []
    loans = Loan.objects.filter(returned_at__isnull=True).select_related("copy__book", "member")
    for loan in loans:
        if not loan.is_overdue:
            continue
        fine = assess_fine_for_loan(loan=loan, as_of_date=as_of_date, assessed_by=assessed_by)
        if fine is not None:
            results.append(fine)
    return results


def _refresh_fine_status(fine: Fine) -> None:
    paid = fine.paid_amount()
    if fine.status == FineStatus.VOIDED:
        return
    if paid >= fine.amount:
        new_status = FineStatus.PAID
    elif paid > 0:
        new_status = FineStatus.PARTIALLY_PAID
    else:
        new_status = FineStatus.OUTSTANDING
    if fine.status != new_status:
        fine.status = new_status
        fine.save(update_fields=["status", "updated_at"])


def _parse_amount(value) -> Decimal:
    try:
        amount = Decimal(str(value)).quantize(TWO_PLACES)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ServiceError("Payment amount must be a valid number.") from exc
    if amount <= 0:
        raise ServiceError("Payment amount must be greater than zero.")
    return amount


@retry_on_sqlite_lock()
def record_fine_payment(
    *,
    fine: Fine,
    amount,
    method: str,
    staff_user,
    submission_token=None,
    reference: str = "",
) -> tuple[Payment, bool]:
    """Record a payment against a fine.

    * Amounts must be positive and cannot exceed the outstanding balance
      (no overpayment policy exists; the rule is enforced explicitly).
    * ``submission_token`` gives duplicate-submission protection: a replay
      returns the original payment with ``created=False`` instead of a second
      charge.
    * The fine row is write-locked FIRST (value-neutral update), so competing
      submissions queue on SQLite's busy timeout and then re-read the fresh
      outstanding balance -- two submissions can never jointly overpay. The
      unique ``submission_token`` additionally collapses duplicate submits of
      the same form to a single payment.
    """
    if submission_token:
        existing = Payment.objects.filter(submission_token=submission_token).first()
        if existing is not None:
            return existing, False

    amount = _parse_amount(amount)

    with transaction.atomic():
        # First statement: take the writer lock on the fine row.
        lock_row(Fine.objects.filter(pk=fine.pk))
        locked_fine = Fine.objects.select_for_update().get(pk=fine.pk)
        if locked_fine.status == FineStatus.VOIDED:
            raise ServiceError("This fine has been voided and cannot accept payments.")
        outstanding = locked_fine.outstanding_amount()
        if amount > outstanding:
            raise ServiceError(f"Payment exceeds the outstanding balance of {outstanding}.")

        payment = Payment.objects.create(
            fine=locked_fine,
            amount=amount,
            method=method,
            reference=(reference or "")[:100],
            submission_token=submission_token,
            recorded_by=staff_user,
        )
        _refresh_fine_status(locked_fine)
    record_audit(
        action=PAYMENT_RECORDED,
        actor=staff_user,
        obj=payment,
        detail={"fine": fine.pk, "amount": str(amount), "method": method},
    )
    return payment, True


@retry_on_sqlite_lock()
@transaction.atomic
def reverse_payment(*, payment: Payment, reason: str, staff_user) -> Payment:
    """Append an auditable reversal row. Original rows are never mutated.

    Concurrency: the fine row is write-locked first so two simultaneous
    reversals of one payment serialise; the loser sees the existing reversal
    and receives the normal error.
    """
    if payment.is_reversal:
        raise ServiceError("A reversal entry cannot be reversed again.")
    if not (reason or "").strip():
        raise ServiceError("A reason is required for a payment reversal.")

    lock_row(Fine.objects.filter(pk=payment.fine_id))
    locked_fine = Fine.objects.select_for_update().get(pk=payment.fine_id)
    if Payment.objects.filter(reverses=payment).exists():
        raise ServiceError("This payment has already been reversed.")

    reversal = Payment.objects.create(
        fine=locked_fine,
        amount=payment.amount,
        method=payment.method,
        is_reversal=True,
        reverses=payment,
        reason=(reason or "")[:200],
        recorded_by=staff_user,
    )
    _refresh_fine_status(locked_fine)
    record_audit(
        action=PAYMENT_REVERSED,
        actor=staff_user,
        obj=reversal,
        detail={"reversed_payment": payment.pk, "reason": (reason or "")[:100]},
    )
    return reversal


@retry_on_sqlite_lock()
@transaction.atomic
def void_fine(*, fine: Fine, reason: str, staff_user) -> Fine:
    """Void a fine with no payments. Fines with payments need reversals first.

    Concurrency: the fine row is write-locked first, so a void racing a
    payment serialises -- whichever lands first, the other re-reads fresh
    state and either voids an unpaid fine or is correctly rejected.
    """
    lock_row(Fine.objects.filter(pk=fine.pk))
    locked_fine = Fine.objects.select_for_update().get(pk=fine.pk)
    if locked_fine.status == FineStatus.VOIDED:
        return locked_fine
    if locked_fine.paid_amount() > 0:
        raise ServiceError("Fines with recorded payments cannot be voided; reverse payments first.")
    if not (reason or "").strip():
        raise ServiceError("A reason is required to void a fine.")
    locked_fine.status = FineStatus.VOIDED
    locked_fine.voided_at = timezone.now()
    locked_fine.voided_by = staff_user
    locked_fine.void_reason = (reason or "")[:200]
    locked_fine.save(
        update_fields=["status", "voided_at", "voided_by", "void_reason", "updated_at"]
    )
    record_audit(
        action=FINE_VOIDED,
        actor=staff_user,
        obj=locked_fine,
        detail={"reason": (reason or "")[:100]},
    )
    return locked_fine


def member_outstanding_total(member) -> Decimal:
    """Total outstanding balance across a member's fines (list/dashboard use)."""
    return Decimal("0") + sum(
        (fine.outstanding_amount() for fine in Fine.objects.filter(loan__member=member)),
        Decimal("0"),
    )
