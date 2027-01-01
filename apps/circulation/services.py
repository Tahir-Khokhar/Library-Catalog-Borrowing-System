"""Circulation services: issuing, returning, and the reservation queue.

Transaction design
------------------
* ``issue_book_copy`` serialises competing issues of the same copy: SQLite
  allows a single writer at a time, so the first committing transaction wins
  and the second sees the copy already on loan; the conditional unique
  constraint on active loans is the final backstop. ``select_for_update()``
  is a documented no-op on SQLite and retained only so the code translates
  to row-locking backends unchanged.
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

from apps.audit.services import (
    LOAN_ISSUED,
    LOAN_RENEWED,
    LOAN_RETURNED,
    RESERVATION_CANCELLED,
    RESERVATION_CREATED,
    RESERVATION_EXPIRED,
    RESERVATION_READY,
    record_audit,
)
from apps.catalog.models import Book, BookCopy, CopyStatus
from apps.circulation.models import Loan, Reservation, ReservationStatus
from apps.finance.models import Fine, FineStatus
from apps.finance.services import assess_fine_for_loan, get_active_policy
from apps.members.models import EffectiveStatus, MemberProfile, MemberStatus
from apps.notifications.services import send_renewal_notice, send_reservation_ready_notice
from core.db_locks import lock_row, retry_on_sqlite_lock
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


@retry_on_sqlite_lock()
@transaction.atomic
def issue_book_copy(*, copy_id: int, member_id: int, staff_user, due_on=None) -> Loan:
    """Issue a specific physical copy to a member.

    Rules enforced (service level, backed by database constraints):
    * copy state must permit issuance (available, or reserved for *this* member),
    * member must be eligible and under the active-loan limit,
    * due date within sane bounds, defaulting to the policy loan duration.

    Concurrency: the member row is write-locked FIRST (value-neutral update),
    so competing issues queue on SQLite's busy timeout and re-read fresh
    state instead of deadlocking or acting on stale loan counts.
    """
    try:
        member = MemberProfile.objects.get(pk=member_id)
    except MemberProfile.DoesNotExist as exc:
        raise NotFoundError("That member does not exist.") from exc

    with transaction.atomic():
        # First statement of the transaction: take the writer lock.
        lock_row(MemberProfile.objects.filter(pk=member.pk))
        member = MemberProfile.objects.select_for_update().select_related("user").get(pk=member.pk)

        policy = get_active_policy()

        try:
            copy = BookCopy.objects.select_for_update().select_related("book").get(pk=copy_id)
        except BookCopy.DoesNotExist as exc:
            raise NotFoundError("That copy does not exist.") from exc

        _ensure_member_eligible(member)

        reservation: Reservation | None = None
        if copy.status == CopyStatus.RESERVED:
            # Copy-level guard: the member's READY reservation must reference
            # THIS exact copy. A title-level check alone would let staff issue
            # member B's held copy to member A, silently breaking B's hold and
            # stranding the other held copy (external review, reproduced).
            reservation = (
                Reservation.objects.select_for_update()
                .filter(
                    book=copy.book,
                    member=member,
                    status=ReservationStatus.READY,
                    fulfilled_copy=copy,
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
                copy=copy,
                member=member,
                issued_by=staff_user,
                issued_at=timezone.now(),
                due_on=due_on,
            )
        except IntegrityError as exc:
            # Conditional unique constraint: someone issued this copy first.
            raise ServiceError("This copy is already on loan.", code="already_issued") from exc

        copy.status = CopyStatus.ON_LOAN
        copy.save(update_fields=["status", "updated_at"])

        # Non-authoritative statistic (never used for availability).
        Book.objects.filter(pk=copy.book_id).update(borrow_count=F("borrow_count") + 1)

        if reservation is not None:
            reservation.status = ReservationStatus.FULFILLED
            reservation.fulfilled_loan = loan
            reservation.fulfilled_copy = copy
            reservation.save()

    record_audit(
        action=LOAN_ISSUED,
        actor=staff_user,
        obj=loan,
        detail={"member": loan.member.card_number, "due_on": str(loan.due_on)},
    )
    logger.info("Loan #%s issued (copy %s) by staff %s.", loan.pk, copy.barcode, staff_user.pk)
    return loan


@retry_on_sqlite_lock()
@transaction.atomic
def return_book_copy(*, loan_id: int, staff_user, note: str = "") -> Loan:
    """Return a loan: stamp the return, assess any fine, allocate the copy.

    Fine assessment and reservation allocation run inside this transaction so
    the invariant "an unreserved returned copy is available or immediately
    re-allocated" always holds.

    Concurrency: the loan row is write-locked FIRST, so two simultaneous
    returns of the same loan are serialised -- the loser re-reads fresh state
    and receives the normal "already been returned" error instead of double-
    stamping the loan.
    """
    try:
        loan = Loan.objects.get(pk=loan_id)
    except Loan.DoesNotExist as exc:
        raise NotFoundError("That loan does not exist.") from exc

    with transaction.atomic():
        # First statement: take the writer lock on the loan row.
        lock_row(Loan.objects.filter(pk=loan.pk))
        loan = (
            Loan.objects.select_for_update()
            .select_related("copy", "copy__book", "member")
            .get(pk=loan.pk)
        )

        if loan.returned_at is not None:
            raise ServiceError("This loan has already been returned.", code="already_returned")

        now = timezone.now()
        loan.returned_at = now
        loan.returned_by = staff_user
        loan.return_note = (note or "")[:200]

        overdue_days = loan.days_overdue
        if overdue_days > 0:
            assess_fine_for_loan(
                loan=loan, as_of_date=timezone.localdate(now), assessed_by=staff_user
            )

        copy = loan.copy
        _allocate_freed_copy(copy, now)
        loan.save()

    record_audit(
        action=LOAN_RETURNED,
        actor=staff_user,
        obj=loan,
        detail={"overdue_days": overdue_days, "note": (note or "")[:100]},
    )
    logger.info("Loan #%s returned (overdue days: %s).", loan.pk, overdue_days)
    return loan


def _allocate_freed_copy(copy: BookCopy, now) -> Reservation | None:
    """Give a freed copy to the oldest waiting reservation, else mark available.

    FIFO by (created_at, id). The claim is an *atomic conditional update* on
    the reservation row (status stays WAITING), so two competing allocations
    can never hand the same reservation two different copies: the loser's
    UPDATE matches 0 rows and the next waiting candidate is claimed instead.
    Runs inside the caller's transaction.
    """
    policy = get_active_policy()
    candidates = Reservation.objects.filter(
        book=copy.book, status=ReservationStatus.WAITING
    ).order_by("created_at", "id")
    for next_reservation in candidates:
        claimed = Reservation.objects.filter(
            pk=next_reservation.pk, status=ReservationStatus.WAITING
        ).update(
            status=ReservationStatus.READY,
            ready_at=now,
            pickup_deadline=now + timedelta(days=policy.reservation_hold_days),
            fulfilled_copy=copy,
        )
        if claimed:
            copy.status = CopyStatus.RESERVED
            copy.save(update_fields=["status", "updated_at"])
            claimed_reservation = Reservation.objects.get(pk=next_reservation.pk)
            record_audit(
                action=RESERVATION_READY,
                obj=claimed_reservation,
                detail={"copy": copy.barcode, "deadline": str(claimed_reservation.pickup_deadline)},
            )
            # Email the member only after the allocation transaction commits.
            transaction.on_commit(
                lambda pk=claimed_reservation.pk: send_reservation_ready_notice(pk)
            )
            return claimed_reservation
    copy.status = CopyStatus.AVAILABLE
    copy.save(update_fields=["status", "updated_at"])
    return None


@retry_on_sqlite_lock()
@transaction.atomic
def create_reservation(*, book_id: int, member: MemberProfile) -> Reservation:
    """Reserve a title when no eligible copy is available.

    Concurrency: the per-(book, member) partial unique constraint is the
    backstop for simultaneous reservations by the same member; the constraint
    violation is translated into the normal user-facing duplicate error.
    The reservation hold window is applied at allocation time, so no policy
    read is needed here.
    """

    try:
        book = Book.objects.get(pk=book_id)
    except Book.DoesNotExist as exc:
        raise NotFoundError("That book does not exist.") from exc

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
        raise ServiceError(
            "You already have an active reservation for this title.", code="duplicate"
        )

    try:
        reservation = Reservation.objects.create(book=book, member=member)
    except IntegrityError as exc:
        # Partial unique constraint: a concurrent duplicate slipped past the
        # pre-check (or the same race in a different process).
        raise ServiceError(
            "You already have an active reservation for this title.", code="duplicate"
        ) from exc
    record_audit(
        action=RESERVATION_CREATED,
        actor=member.user,
        obj=reservation,
        detail={"book": book.title},
    )
    logger.info("Reservation #%s created for book %s.", reservation.pk, book.pk)
    return reservation


@retry_on_sqlite_lock()
@transaction.atomic
def cancel_reservation(
    *,
    reservation_id: int,
    actor_member: MemberProfile | None = None,
    staff_user=None,
    reason: str = "",
) -> Reservation:
    """Cancel an active reservation. Members may only cancel their own."""
    try:
        reservation = (
            Reservation.objects.select_for_update().select_related("book").get(pk=reservation_id)
        )
    except Reservation.DoesNotExist as exc:
        raise NotFoundError("That reservation does not exist.") from exc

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
        copy = (
            BookCopy.objects.select_for_update()
            .select_related("book")
            .get(pk=reservation.fulfilled_copy_id)
        )
        reservation.fulfilled_copy = None
        reservation.save(update_fields=["fulfilled_copy", "updated_at"])
        _allocate_freed_copy(copy, timezone.now())

    actor = staff_user or (actor_member.user if actor_member is not None else None)
    record_audit(
        action=RESERVATION_CANCELLED,
        actor=actor,
        obj=reservation,
        detail={"reason": reservation.cancellation_reason[:100]},
    )
    return reservation


@retry_on_sqlite_lock()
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
        record_audit(
            action=RESERVATION_EXPIRED, obj=reservation, detail={"book": reservation.book.title}
        )
        expired.append(reservation)
        if reservation.fulfilled_copy_id:
            copy = (
                BookCopy.objects.select_for_update()
                .select_related("book")
                .get(pk=reservation.fulfilled_copy_id)
            )
            reservation.fulfilled_copy = None
            reservation.save(update_fields=["fulfilled_copy", "updated_at"])
            _allocate_freed_copy(copy, now)
    if expired:
        logger.info("Expired %s reservations past pickup deadline.", len(expired))
    return expired


@retry_on_sqlite_lock()
@transaction.atomic
def renew_loan(*, loan_id: int, actor_member: MemberProfile | None = None, staff_user=None) -> Loan:
    """Extend an active loan by one policy loan-period.

    Renewal rules (all policy-driven, enforced in this service):
    * only the borrowing member or staff may renew;
    * the loan must be active and not overdue;
    * the member must be eligible (active membership, active account);
    * ``Loan.renewals_count`` must be below ``policy.max_renewals``;
    * the loan must carry no outstanding fine;
    * the title must have no waiting/ready reservation (a queued member takes
      priority over an extension).

    The new due date is ``max(today, current due date) + policy.loan_days``,
    bounded by the same administrative cap used at issue time.

    Concurrency: the loan row is write-locked first (same pattern as
    ``return_book_copy``), so parallel renewal/return attempts serialise.
    """
    policy = get_active_policy()

    try:
        loan = Loan.objects.get(pk=loan_id)
    except Loan.DoesNotExist as exc:
        raise NotFoundError("That loan does not exist.") from exc

    if actor_member is not None and loan.member_id != actor_member.id:
        # Do not confirm foreign loans to non-owners (IDOR defence in depth).
        raise NotFoundError("That loan does not exist.")

    with transaction.atomic():
        # First statement: take the writer lock on the loan row.
        lock_row(Loan.objects.filter(pk=loan.pk))
        loan = (
            Loan.objects.select_for_update().select_related("copy__book", "member").get(pk=loan.pk)
        )

        if loan.returned_at is not None:
            raise ServiceError("Returned loans cannot be renewed.", code="returned")
        if loan.is_overdue:
            raise ServiceError(
                "Overdue loans cannot be renewed — please return the item first.",
                code="overdue",
            )
        _ensure_member_eligible(loan.member)

        if loan.renewals_count >= policy.max_renewals:
            raise ServiceError(
                f"Renewal limit reached ({policy.max_renewals} per loan).", code="renewal_limit"
            )

        fine_exists = Fine.objects.filter(loan=loan).exclude(status=FineStatus.VOIDED).exists()
        if fine_exists:
            outstanding = Fine.objects.get(loan=loan).outstanding_amount()
            if outstanding > 0:
                raise ServiceError(
                    "Loans with an outstanding fine cannot be renewed.", code="fine_outstanding"
                )

        reserved = Reservation.objects.filter(
            book=loan.copy.book, status__in=[ReservationStatus.WAITING, ReservationStatus.READY]
        ).exists()
        if reserved:
            raise ServiceError(
                "This title is reserved by another member and cannot be renewed.",
                code="reserved",
            )

        today = timezone.localdate()
        new_due = max(today, loan.due_on) + timedelta(days=policy.loan_days)
        if (new_due - today).days > DUE_DATE_MAX_DAYS:
            raise ServiceError(
                f"The renewed due date cannot be more than {DUE_DATE_MAX_DAYS} days ahead.",
                code="due_date",
            )

        loan.due_on = new_due
        loan.renewals_count = F("renewals_count") + 1
        loan.save(update_fields=["due_on", "renewals_count", "updated_at"])
        loan.refresh_from_db()
        actor = staff_user or (actor_member.user if actor_member is not None else None)
        record_audit(
            action=LOAN_RENEWED, actor=actor, obj=loan, detail={"new_due_on": str(new_due)}
        )
        # Confirm by email once the renewal transaction commits.
        transaction.on_commit(lambda pk=loan.pk: send_renewal_notice(pk))

    logger.info("Loan #%s renewed to %s (renewal %s).", loan.pk, loan.due_on, loan.renewals_count)
    return loan
