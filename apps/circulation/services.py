"""Circulation services: issuing, returning, and the reservation queue.

Transaction design
------------------
* ``issue_book_copy`` locks the copy row (and the member row) so two competing
  issues cannot both proceed on PostgreSQL; on SQLite the single-writer
  database lock provides an equivalent guarantee and the conditional unique
  constraint on active loans is the final backstop on every backend.
* ``return_book_copy`` assesses any overdue fine *and* allocates the returned
  copy to the next waiting reservation inside the same transaction, so the
  copy can never sit in limbo between "returned" and "allocated".
* Reservation expiry is a management-command entry point (testable), not a
  hidden timer.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from apps.catalog.models import Book, BookCopy, CopyStatus
from apps.circulation.models import Loan, Reservation, ReservationStatus
from apps.finance.services import assess_fine_for_loan, get_active_policy
from apps.members.models import EffectiveStatus, MemberProfile, MemberStatus
from core.exceptions import NotFoundError, ServiceError

logger = logging.getLogger("library.circulation")

# Administrative guard: staff cannot set a due date more than this far out.
DUE_DATE_MAX_DAYS = 180


def _ensure_member_eligible(member: MemberProfile) -> None:
    if not member.user.is_active:
        raise ServiceError("This member's user account is disabled.", code="member")
    if member.status == MemberStatus.SUSPENDED:
        raise ServiceError("This membership is suspended; borrowing is not allowed.", code="member")
    if member.effective_status == EffectiveStatus.EXPIRED:
        raise ServiceError("This membership has expired; borrowing is not allowed.", code="member")


def _active_loan_count(member: MemberProfile) -> int:
    return member.loans.filter(returned_at__isnull=True).count()


@transaction.atomic
def issue_book_copy(*, copy_id: int, member_id: int, staff_user, due_on=None) -> Loan:
    """Issue a specific physical copy to a member.

    Rules enforced (service level, backed by database constraints):
    * copy state must permit issuance (available, or reserved for *this* member),
    * member must be eligible and under the active-loan limit,
    * due date within sane bounds, defaulting to the policy loan duration.
    """
    policy = get_active_policy()

    try:
        copy = BookCopy.objects.select_for_update().select_related("book").get(pk=copy_id)
    except BookCopy.DoesNotExist:
        raise NotFoundError("That copy does not exist.")

    try:
        member = MemberProfile.objects.select_for_update().select_related("user").get(pk=member_id)
    except MemberProfile.DoesNotExist:
        raise NotFoundError("That member does not exist.")

    _ensure_member_eligible(member)

    reservation: Reservation | None = None
    if copy.status == CopyStatus.RESERVED:
        reservation = (
            Reservation.objects.select_for_update()
            .filter(
                book=copy.book,
                member=member,
                status=ReservationStatus.READY,
            )
            .first()
        )
        if reservation is None:
            raise ServiceError(
                "This copy is held for pickup by another member and cannot be issued.",
                code="reserved_for_other",
            )
    elif not copy.is_issuable():
        raise ServiceError(f"This copy is {copy.get_status_display()} and cannot be issued.")

    if _active_loan_count(member) >= policy.max_active_loans:
        raise ServiceError(
            f"Borrowing limit reached ({policy.max_active_loans} active loans).",
            code="loan_limit",
        )

    today = timezone.localdate()
    due_on = due_on or today + timedelta(days=policy.loan_days)
    if due_on < today:
        raise ServiceError("The due date cannot be in the past.", code="due_date")
    if (due_on - today).days > DUE_DATE_MAX_DAYS:
        raise ServiceError(
            f"The due date cannot be more than {DUE_DATE_MAX_DAYS} days ahead.", code="due_date"
        )

    try:
        loan = Loan.objects.create(
            copy=copy, member=member, issued_by=staff_user, issued_at=timezone.now(), due_on=due_on
        )
    except IntegrityError:
        # Conditional unique constraint: someone issued this copy first.
        raise ServiceError("This copy is already on loan.", code="already_issued")

    copy.status = CopyStatus.ON_LOAN
    copy.save(update_fields=["status", "updated_at"])

    # Non-authoritative statistic (never used for availability).
    Book.objects.filter(pk=copy.book_id).update(borrow_count=F("borrow_count") + 1)

    if reservation is not None:
        reservation.status = ReservationStatus.FULFILLED
        reservation.fulfilled_loan = loan
        reservation.fulfilled_copy = copy
        reservation.save()

    logger.info("Loan #%s issued (copy %s) by staff %s.", loan.pk, copy.barcode, staff_user.pk)
    return loan


@transaction.atomic
def return_book_copy(*, loan_id: int, staff_user, note: str = "") -> Loan:
    """Return a loan: stamp the return, assess any fine, allocate the copy.

    Fine assessment and reservation allocation run inside this transaction so
    the invariant "an unreserved returned copy is available or immediately
    re-allocated" always holds.
    """
    try:
        loan = (
            Loan.objects.select_for_update()
            .select_related("copy", "copy__book", "member")
            .get(pk=loan_id)
        )
    except Loan.DoesNotExist:
        raise NotFoundError("That loan does not exist.")

    if loan.returned_at is not None:
        raise ServiceError("This loan has already been returned.", code="already_returned")

    now = timezone.now()
    loan.returned_at = now
    loan.returned_by = staff_user
    loan.return_note = (note or "")[:200]

    overdue_days = loan.days_overdue
    if overdue_days > 0:
        assess_fine_for_loan(loan=loan, as_of_date=timezone.localdate(now), assessed_by=staff_user)

    copy = loan.copy
    _allocate_freed_copy(copy, now)
    loan.save()

    logger.info("Loan #%s returned (overdue days: %s).", loan.pk, overdue_days)
    return loan


def _allocate_freed_copy(copy: BookCopy, now) -> Reservation | None:
    """Give a freed copy to the oldest waiting reservation, else mark available.

    FIFO by (created_at, id). Runs inside the caller's transaction.
    """
    policy = get_active_policy()
    next_reservation = (
        Reservation.objects.select_for_update()
        .filter(book=copy.book, status=ReservationStatus.WAITING)
        .order_by("created_at", "id")
        .first()
    )
    if next_reservation is None:
        copy.status = CopyStatus.AVAILABLE
        copy.save(update_fields=["status", "updated_at"])
        return None

    next_reservation.status = ReservationStatus.READY
    next_reservation.ready_at = now
    next_reservation.pickup_deadline = now + timedelta(days=policy.reservation_hold_days)
    next_reservation.fulfilled_copy = copy
    next_reservation.save()

    copy.status = CopyStatus.RESERVED
    copy.save(update_fields=["status", "updated_at"])
    return next_reservation


@transaction.atomic
def create_reservation(*, book_id: int, member: MemberProfile) -> Reservation:
    """Reserve a title when no eligible copy is available."""
    policy = get_active_policy()  # hold window used at allocation time

    try:
        book = Book.objects.get(pk=book_id)
    except Book.DoesNotExist:
        raise NotFoundError("That book does not exist.")

    if book.is_archived:
        raise ServiceError("Archived titles cannot be reserved.", code="archived")

    _ensure_member_eligible(member)

    if book.copies.filter(status=CopyStatus.AVAILABLE).exists():
        raise ServiceError(
            "A copy of this title is available now — please borrow it instead of reserving.",
            code="copy_available",
        )

    duplicate = Reservation.objects.filter(
        book=book,
        member=member,
        status__in=[ReservationStatus.WAITING, ReservationStatus.READY],
    ).exists()
    if duplicate:
        raise ServiceError("You already have an active reservation for this title.", code="duplicate")

    reservation = Reservation.objects.create(book=book, member=member)
    logger.info("Reservation #%s created for book %s.", reservation.pk, book.pk)
    return reservation


@transaction.atomic
def cancel_reservation(
    *, reservation_id: int, actor_member: MemberProfile | None = None, staff_user=None,
    reason: str = "",
) -> Reservation:
    """Cancel an active reservation. Members may only cancel their own."""
    try:
        reservation = Reservation.objects.select_for_update().select_related("book").get(
            pk=reservation_id
        )
    except Reservation.DoesNotExist:
        raise NotFoundError("That reservation does not exist.")

    if actor_member is not None and reservation.member_id != actor_member.id:
        # Deliberately not "not yours" -- do not confirm foreign object existence.
        raise NotFoundError("That reservation does not exist.")

    if reservation.status not in (ReservationStatus.WAITING, ReservationStatus.READY):
        raise ServiceError("Only active reservations can be cancelled.", code="state")

    was_ready = reservation.status == ReservationStatus.READY
    reservation.status = ReservationStatus.CANCELLED
    reservation.cancelled_at = timezone.now()
    reservation.cancellation_reason = (reason or "Cancelled")[:200]
    reservation.save()

    if was_ready and reservation.fulfilled_copy_id:
        copy = BookCopy.objects.select_for_update().select_related("book").get(
            pk=reservation.fulfilled_copy_id
        )
        reservation.fulfilled_copy = None
        reservation.save(update_fields=["fulfilled_copy", "updated_at"])
        _allocate_freed_copy(copy, timezone.now())

    return reservation


@transaction.atomic
def expire_ready_reservations(now=None) -> list[Reservation]:
    """Expire reservations whose pickup window closed; re-allocate held copies.

    Entry point for the ``expire_reservations`` management command (cron).
    Deterministic and idempotent: already-expired rows are never touched.
    """
    now = now or timezone.now()
    stale = (
        Reservation.objects.select_for_update()
        .select_related("book")
        .filter(status=ReservationStatus.READY, pickup_deadline__lt=now)
        .order_by("created_at", "id")
    )
    expired: list[Reservation] = []
    for reservation in stale:
        reservation.status = ReservationStatus.EXPIRED
        reservation.save(update_fields=["status", "updated_at"])
        expired.append(reservation)
        if reservation.fulfilled_copy_id:
            copy = BookCopy.objects.select_for_update().select_related("book").get(
                pk=reservation.fulfilled_copy_id
            )
            reservation.fulfilled_copy = None
            reservation.save(update_fields=["fulfilled_copy", "updated_at"])
            _allocate_freed_copy(copy, now)
    if expired:
        logger.info("Expired %s reservations past pickup deadline.", len(expired))
    return expired


def member_active_loan_count(member: MemberProfile) -> int:
    return _active_loan_count(member)
