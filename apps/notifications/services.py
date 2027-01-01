"""Library notification service: composition, delivery, retries, sweeps.

Guarantees
----------
* **Idempotent**: the ``NotificationLog`` row (partial-unique per scope+kind)
  is the dedup marker — no notification is ever delivered twice.
* **Failure-tolerant**: backend errors never propagate to the caller (a broken
  SMTP server can never fail a loan, renewal or fine workflow).
* **Retryable**: failed rows are retried by ``send_notifications`` (cron) up to
  ``NOTIFICATION_MAX_ATTEMPTS``; delivery state and a *sanitised* error are
  recorded on the row (notification history).
* **Private**: bodies contain library facts only; logs carry scope ids, never
  recipient addresses; exception strings have emails masked before storage.
* **Scheduled, not inline**: sweeps are called from the ``send_notifications``
  management command; workflow hooks (issue/renewal/fine/reservation-ready)
  schedule single sends via ``transaction.on_commit`` so nothing is emailed
  before the triggering transaction is durable.
"""

from __future__ import annotations

import contextlib
import logging
import re
from datetime import timedelta

from django.conf import settings
from django.core.mail import send_mail
from django.utils import timezone

from apps.circulation.models import Loan, Reservation, ReservationStatus
from apps.finance.models import Fine
from apps.notifications.models import NotificationKind, NotificationLog, NotificationStatus

logger = logging.getLogger("library.notifications")

_EMAIL_LIKE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def _mask_addresses(text: str) -> str:
    """Mask any email-looking substring so errors/log lines stay PII-free."""
    return _EMAIL_LIKE.sub("<addr>", text or "")


def _max_attempts() -> int:
    return max(1, getattr(settings, "NOTIFICATION_MAX_ATTEMPTS", 3))


# ---------------------------------------------------------------------------
# Composition (deterministic per scope+kind so retries can rebuild messages)
# ---------------------------------------------------------------------------


def _loan_message(loan: Loan, kind: NotificationKind) -> tuple[str, str]:
    title = loan.copy.book.title
    copy_number = loan.copy.copy_number
    due = loan.due_on.isoformat()
    name = loan.member.display_name
    item = f'"{title}" (copy #{copy_number})'
    if kind == NotificationKind.DUE_NOTICE:
        subject = f"Library loan due on {due}"
        body = (
            f"Hello {name},\n\n"
            f"Your borrowed item {item} is due back on {due}.\n\n"
            "Please return the item on time to avoid overdue fines.\n\n"
            "-- The Library"
        )
    elif kind == NotificationKind.DUE_REMINDER:
        subject = f"Reminder: library loan due on {due}"
        body = (
            f"Hello {name},\n\n"
            f"A friendly reminder: {item} is due back on {due}.\n\n"
            "You can return it at the desk, or renew it online if the title "
            "has no waiting reservation and you have not reached the renewal limit.\n\n"
            "-- The Library"
        )
    elif kind == NotificationKind.OVERDUE_NOTICE:
        days = loan.days_overdue
        subject = f"Overdue: {title} was due on {due}"
        body = (
            f"Hello {name},\n\n"
            f"Your borrowed item {item} is {days} day(s) overdue (due {due}).\n\n"
            "Overdue items accrue fines per the library policy. Please return "
            "the item as soon as possible; the fine stops growing on return.\n\n"
            "-- The Library"
        )
    elif kind == NotificationKind.RENEWAL_NOTICE:
        subject = f"Loan renewed — new due date {due}"
        body = (
            f"Hello {name},\n\n"
            f"Your loan for {item} has been renewed. The new due date is {due}.\n\n"
            "-- The Library"
        )
    elif kind == NotificationKind.FINE_NOTICE:
        fine = None
        with contextlib.suppress(Fine.DoesNotExist):
            fine = loan.fine
        amount = fine.amount if fine is not None else ""
        subject = f"Fine assessed for {title}"
        body = (
            f"Hello {name},\n\n"
            f"A fine of {amount} has been assessed for {item}, which was returned "
            f"overdue (due {due}).\n\n"
            "You can settle it at the library desk. Outstanding fines block "
            "borrowing and renewals.\n\n"
            "-- The Library"
        )
    else:  # pragma: no cover - guarded by callers
        raise ValueError(f"Kind {kind} is not loan-scoped.")
    return subject, body


def _reservation_message(reservation: Reservation, kind: NotificationKind) -> tuple[str, str]:
    title = reservation.book.title
    name = reservation.member.display_name
    if kind == NotificationKind.RESERVATION_READY:
        deadline = (
            timezone.localtime(reservation.pickup_deadline).strftime("%Y-%m-%d %H:%M")
            if reservation.pickup_deadline
            else "soon"
        )
        subject = f'Reservation ready for pickup: "{title}"'
        body = (
            f"Hello {name},\n\n"
            f'Good news: your reservation for "{title}" is ready for pickup. '
            f"Please collect it by {deadline}; after that the hold is released "
            "to the next member.\n\n"
            "-- The Library"
        )
    elif kind == NotificationKind.RESERVATION_DEADLINE:
        deadline = (
            timezone.localtime(reservation.pickup_deadline).strftime("%Y-%m-%d %H:%M")
            if reservation.pickup_deadline
            else "soon"
        )
        subject = f'Pickup deadline reminder: "{title}"'
        body = (
            f"Hello {name},\n\n"
            f'Your held copy of "{title}" must be collected by {deadline}. '
            "Uncollected holds expire and the copy returns to the shelf.\n\n"
            "-- The Library"
        )
    else:  # pragma: no cover - guarded by callers
        raise ValueError(f"Kind {kind} is not reservation-scoped.")
    return subject, body


def compose_message(log: NotificationLog) -> tuple[str, str]:
    """Build (subject, body) from the row's scope and kind (retry-safe)."""
    if log.reservation_id is not None:
        return _reservation_message(log.reservation, NotificationKind(log.kind))
    return _loan_message(log.loan, NotificationKind(log.kind))


def _recipient_for(log: NotificationLog) -> str:
    user = log.reservation.member.user if log.reservation_id is not None else log.loan.member.user
    return (getattr(user, "email", "") or "").strip()


# ---------------------------------------------------------------------------
# Delivery
# ---------------------------------------------------------------------------


def _get_or_create_log(scope, kind: NotificationKind) -> NotificationLog:
    """Idempotent row acquisition for a scope (Loan or Reservation)."""
    if isinstance(scope, Reservation):
        log, _ = NotificationLog.objects.get_or_create(reservation=scope, kind=kind)
    else:
        log, _ = NotificationLog.objects.get_or_create(loan=scope, kind=kind)
    return log


def _deliver(log: NotificationLog) -> bool:
    """Attempt delivery for one log row. Never raises.

    Returns ``True`` only when an email was actually sent on this call.
    """
    if log.status in (NotificationStatus.SENT, NotificationStatus.ABANDONED):
        return False
    if log.status == NotificationStatus.FAILED and log.attempts >= _max_attempts():
        log.status = NotificationStatus.ABANDONED
        log.save(update_fields=["status"])
        return False

    recipient = _recipient_for(log)
    if not recipient:
        log.status = NotificationStatus.ABANDONED
        log.last_error = "no recipient address on file"
        log.save(update_fields=["status", "last_error"])
        logger.info("Notification %s skipped: no recipient address.", log.pk)
        return False

    subject, body = compose_message(log)
    now = timezone.now()
    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient],
            fail_silently=False,
        )
    except Exception as exc:  # noqa: BLE001 - delivery must never break the caller
        attempts = log.attempts + 1
        gave_up = attempts >= _max_attempts()
        log.attempts = attempts
        log.status = NotificationStatus.ABANDONED if gave_up else NotificationStatus.FAILED
        log.last_attempt_at = now
        log.last_error = _mask_addresses(str(exc))[:200]
        log.save(update_fields=["status", "attempts", "last_attempt_at", "last_error"])
        scope_desc = (
            f"reservation {log.reservation_id}"
            if log.reservation_id is not None
            else f"loan {log.loan_id}"
        )
        # logger.error (not .exception): the raw traceback of an SMTP error can
        # embed recipient addresses. Type name + masked message only.
        logger.error(
            "Notification (%s) delivery failed for %s; %s. Error: %s: %s",
            log.kind,
            scope_desc,
            "abandoning" if gave_up else "will retry",
            type(exc).__name__,
            log.last_error,
        )
        return False

    log.attempts += 1
    log.status = NotificationStatus.SENT
    log.sent_at = now
    log.last_attempt_at = now
    log.last_error = ""
    log.save(update_fields=["status", "attempts", "sent_at", "last_attempt_at", "last_error"])
    logger.info("Notification (%s) sent for row %s.", log.kind, log.pk)
    return True


def _scope_select_related(log: NotificationLog) -> NotificationLog:
    if log.reservation_id is not None:
        return NotificationLog.objects.select_related(
            "reservation__book", "reservation__member__user"
        ).get(pk=log.pk)
    return NotificationLog.objects.select_related(
        "loan__copy__book", "loan__member__user", "loan__fine"
    ).get(pk=log.pk)


# ---------------------------------------------------------------------------
# Single-event hooks (called via transaction.on_commit from workflows)
# ---------------------------------------------------------------------------


def send_due_date_notice(loan_id: int) -> bool:
    """Due-date notice on issue (existing behaviour, now with history)."""
    try:
        log = NotificationLog.objects.get(loan_id=loan_id, kind=NotificationKind.DUE_NOTICE)
    except NotificationLog.DoesNotExist:
        try:
            loan = Loan.objects.get(pk=loan_id)
        except Loan.DoesNotExist:
            logger.warning("Due-date notice skipped: loan %s no longer exists.", loan_id)
            return False
        log = _get_or_create_log(loan, NotificationKind.DUE_NOTICE)
    return _deliver(_scope_select_related(log))


def send_renewal_notice(loan_id: int) -> bool:
    try:
        loan = Loan.objects.get(pk=loan_id)
    except Loan.DoesNotExist:
        logger.warning("Renewal notice skipped: loan %s no longer exists.", loan_id)
        return False
    return _deliver(
        _scope_select_related(_get_or_create_log(loan, NotificationKind.RENEWAL_NOTICE))
    )


def send_fine_notice(fine_id: int) -> bool:
    try:
        fine = Fine.objects.select_related("loan").get(pk=fine_id)
    except Fine.DoesNotExist:
        logger.warning("Fine notice skipped: fine %s no longer exists.", fine_id)
        return False
    return _deliver(
        _scope_select_related(_get_or_create_log(fine.loan, NotificationKind.FINE_NOTICE))
    )


def send_reservation_ready_notice(reservation_id: int) -> bool:
    try:
        reservation = Reservation.objects.get(pk=reservation_id)
    except Reservation.DoesNotExist:
        logger.warning(
            "Reservation notice skipped: reservation %s no longer exists.", reservation_id
        )
        return False
    return _deliver(
        _scope_select_related(_get_or_create_log(reservation, NotificationKind.RESERVATION_READY))
    )


def has_due_notice_been_sent(loan_id: int) -> bool:
    return NotificationLog.objects.filter(
        loan_id=loan_id, kind=NotificationKind.DUE_NOTICE
    ).exists()


# ---------------------------------------------------------------------------
# Scheduled sweeps (send_notifications command / cron)
# ---------------------------------------------------------------------------


def _batch_limit() -> int:
    return max(1, getattr(settings, "NOTIFICATION_SWEEP_BATCH_LIMIT", 500))


def send_due_date_reminders(*, now=None) -> int:
    """One reminder per active loan due within the reminder window."""
    now = now or timezone.now()
    today = timezone.localdate(now)
    window = max(0, getattr(settings, "NOTIFICATION_REMINDER_DAYS_AHEAD", 2))
    horizon = today + timedelta(days=window)
    loans = (
        Loan.objects.filter(
            returned_at__isnull=True,
            due_on__gte=today,
            due_on__lte=horizon,
        )
        .select_related("copy__book", "member__user")
        .order_by("due_on", "id")[: _batch_limit()]
    )
    sent = 0
    for loan in loans:
        if _deliver(_get_or_create_log(loan, NotificationKind.DUE_REMINDER)):
            sent += 1
    return sent


def send_overdue_notices(*, now=None) -> int:
    """One overdue notice per active loan the first time it is overdue."""
    now = now or timezone.now()
    today = timezone.localdate(now)
    loans = (
        Loan.objects.filter(returned_at__isnull=True, due_on__lt=today)
        .select_related("copy__book", "member__user")
        .order_by("due_on", "id")[: _batch_limit()]
    )
    sent = 0
    for loan in loans:
        if _deliver(_get_or_create_log(loan, NotificationKind.OVERDUE_NOTICE)):
            sent += 1
    return sent


def send_pickup_deadline_reminders(*, now=None) -> int:
    """Remind members with holds expiring within the configured window."""
    now = now or timezone.now()
    hours = max(1, getattr(settings, "NOTIFICATION_DEADLINE_REMINDER_HOURS", 24))
    reservations = (
        Reservation.objects.filter(
            status=ReservationStatus.READY,
            pickup_deadline__gt=now,
            pickup_deadline__lte=now + timedelta(hours=hours),
        )
        .select_related("book", "member__user")
        .order_by("pickup_deadline", "id")[: _batch_limit()]
    )
    sent = 0
    for reservation in reservations:
        if _deliver(_get_or_create_log(reservation, NotificationKind.RESERVATION_DEADLINE)):
            sent += 1
    return sent


def retry_failed_notifications() -> int:
    """Re-attempt pending/failed deliveries within the retry budget."""
    rows = NotificationLog.objects.filter(
        status__in=[NotificationStatus.PENDING, NotificationStatus.FAILED]
    ).order_by("created_at")[: _batch_limit()]
    sent = 0
    for row in rows:
        if _deliver(_scope_select_related(row)):
            sent += 1
    return sent


def run_notification_sweep() -> dict[str, int]:
    """Full scheduled pass: reminders, overdue, deadline reminders, retries.

    Idempotent — safe to run from cron every few minutes.
    """
    return {
        "due_reminders": send_due_date_reminders(),
        "overdue_notices": send_overdue_notices(),
        "deadline_reminders": send_pickup_deadline_reminders(),
        "retries": retry_failed_notifications(),
    }
