"""Due-date notification: on-commit scheduling, idempotency, failure handling.

``TestCase`` wraps every test in an outer transaction, so real commits never
happen inside tests. ``captureOnCommitCallbacks`` is the documented way to
exercise ``transaction.on_commit`` behaviour deterministically.
"""

from datetime import timedelta
from unittest.mock import patch

from django.core import mail
from django.db import transaction
from django.db.models.signals import post_save
from django.test import TestCase
from django.utils import timezone

from apps.circulation import services as circulation
from apps.circulation.models import Loan
from apps.notifications.models import NotificationLog
from apps.notifications.services import (
    has_due_notice_been_sent,
    send_due_date_notice,
)
from tests.helpers import make_book, make_copy, make_member, make_staff_user


def _issue_logged_in_copy(member=None, title=None):
    staff = make_staff_user()
    member = member or make_member()
    copy = make_copy(make_book(title=title))
    loan = circulation.issue_book_copy(copy_id=copy.pk, member_id=member.pk, staff_user=staff)
    return loan, member, staff


class OnCommitBehaviourTests(TestCase):
    def test_no_email_before_transaction_commit(self):
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with transaction.atomic():
                loan, member, _staff = _issue_logged_in_copy()
                # Savepoint released inside the test transaction: still not "sent".
                self.assertFalse(has_due_notice_been_sent(loan.pk))
                self.assertEqual(len(mail.outbox), 0)
            # The on_commit callback is registered but has not run yet.
            self.assertFalse(has_due_notice_been_sent(loan.pk))
            self.assertEqual(len(mail.outbox), 0)
        # capture context exits -> scheduled callbacks execute (simulated commit).
        self.assertEqual(len(callbacks), 1)
        self.assertTrue(has_due_notice_been_sent(loan.pk))
        self.assertEqual(len(mail.outbox), 1)

    def test_email_contains_due_date_and_title(self):
        with self.captureOnCommitCallbacks(execute=True):
            loan, member, _staff = _issue_logged_in_copy(title="Notification Target")
        self.assertEqual(len(mail.outbox), 1)
        body = mail.outbox[0].body
        self.assertIn(loan.due_on.isoformat(), body)
        self.assertIn("Notification Target", body)
        self.assertEqual(mail.outbox[0].to, [member.user.email])


class IdempotencyTests(TestCase):
    def test_duplicate_signal_fires_single_email(self):
        with self.captureOnCommitCallbacks(execute=True):
            loan, _member, _staff = _issue_logged_in_copy()
        self.assertEqual(len(mail.outbox), 1)
        # Replay the post_save path (created=False on update): no new notice.
        loan.save()
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(NotificationLog.objects.filter(loan=loan).count(), 1)

    def test_service_called_twice_is_noop(self):
        with self.captureOnCommitCallbacks(execute=True):
            loan, _member, _staff = _issue_logged_in_copy()
        self.assertEqual(len(mail.outbox), 1)
        self.assertFalse(send_due_date_notice(loan.pk))
        self.assertEqual(len(mail.outbox), 1)

    def test_raw_signal_dispatch_does_not_schedule_send(self):
        """raw=True (loaddata/fixtures) must never schedule an email."""
        staff = make_staff_user()
        member = make_member()
        copy = make_copy(make_book())
        loan = Loan(
            copy=copy, member=member, issued_by=staff,
            issued_at=timezone.now(), due_on=timezone.localdate() + timedelta(days=7),
        )
        post_save.send(
            sender=Loan, instance=loan, created=True, raw=True, using="default", update_fields=None
        )
        # The unsaved instance has no pk; count rows at the table level.
        self.assertEqual(NotificationLog.objects.count(), 0)


class FailureHandlingTests(TestCase):
    def test_backend_failure_does_not_raise_and_is_logged(self):
        def broken_send(**kwargs):
            raise ConnectionError("SMTP down")

        with patch("apps.notifications.services.send_mail", side_effect=broken_send):
            with self.captureOnCommitCallbacks(execute=True):
                loan, _member, _staff = _issue_logged_in_copy()
        # Log row exists (at-most-once marker) but no email went out and no
        # exception propagated to the issue flow.
        self.assertTrue(has_due_notice_been_sent(loan.pk))
        self.assertEqual(len(mail.outbox), 0)

    def test_no_personal_data_in_logs(self):
        import logging

        member = make_member()
        member.user.email = "secret.person@example.org"
        member.user.save()

        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))

        logger = logging.getLogger("library.notifications")
        handler = Capture()
        logger.addHandler(handler)
        try:
            with patch(
                "apps.notifications.services.send_mail", side_effect=ConnectionError("down")
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    loan, _member, _staff = _issue_logged_in_copy(member=member)
        finally:
            logger.removeHandler(handler)

        joined = "\n".join(records)
        self.assertNotIn("secret.person@example.org", joined)

    def test_member_without_email_is_recorded_without_send(self):
        member = make_member()
        member.user.email = ""
        member.user.save()
        with self.captureOnCommitCallbacks(execute=True):
            loan, _member, _staff = _issue_logged_in_copy(member=member)
        self.assertTrue(has_due_notice_been_sent(loan.pk))
        self.assertEqual(len(mail.outbox), 0)
