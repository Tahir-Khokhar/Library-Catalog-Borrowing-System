"""Due-date notification service.

Guarantees:
* **At-most-once delivery** per (loan, kind): the unique ``NotificationLog``
  row is the idempotency marker.
* Delivery failures are logged (loan id only, never recipient addresses or
  secrets) and never propagate to the caller, so a broken SMTP server can
  never fail a loan issuance.
* Called exclusively via ``transaction.on_commit`` (see ``signals.py``) so no
  email is sent before the loan is durably committed.
"""

from __future__ import annotations

import logging

from django.conf import settings
from django.core.mail import send_mail

from apps.circulation.models import Loan
from apps.notifications.models import NotificationKind, NotificationLog
from core.utils import mask_email

logger = logging.getLogger("library.notifications")


def send_due_date_notice(loan_id: int) -> bool:
    """Send the due-date notice for a loan exactly once.

    Returns ``True`` when an email was actually sent, ``False`` otherwise
    (already sent, no recipient address, or delivery failure -- failures are
    logged, not raised).
    """
    try:
        loan = Loan.objects.select_related("member__user").get(pk=loan_id)
    except Loan.DoesNotExist:
        logger.warning("Due-date notice skipped: loan %s no longer exists.", loan_id)
        return False

    _, created = NotificationLog.objects.get_or_create(
        loan=loan, kind=NotificationKind.DUE_NOTICE
    )
    if not created:
        logger.info("Due-date notice for loan %s already sent; skipping.", loan_id)
        return False

    user = loan.member.user
    recipient = (getattr(user, "email", "") or "").strip()
    if not recipient:
        logger.info(
            "Loan %s: member has no email address; notice recorded without send.", loan_id
        )
        return False

    subject = f"Library loan due on {loan.due_on.isoformat()}"
    body = (
        f"Hello {loan.member.display_name},\n\n"
        f"Your borrowed item \"{loan.copy.book.title}\" (copy #{loan.copy.copy_number}) "
        f"is due back on {loan.due_on.isoformat()}.\n\n"
        "Please return the item on time to avoid overdue fines.\n\n"
        "-- The Library"
    )

    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[recipient],
            fail_silently=False,
        )
    except Exception:  # noqa: BLE001 - any backend failure must not propagate
        logger.exception("Due-date email delivery failed for loan %s.", loan_id)
        return False

    logger.info(
        "Due-date notice sent for loan %s to %s.", loan_id, mask_email(recipient)
    )
    return True


def has_due_notice_been_sent(loan_id: int) -> bool:
    return NotificationLog.objects.filter(
        loan_id=loan_id, kind=NotificationKind.DUE_NOTICE
    ).exists()
