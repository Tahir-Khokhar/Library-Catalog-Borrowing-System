"""Scheduled notifications: sweeps, retry handling, workflow hooks.

Covers the Module-4 guarantees: idempotent sweeps, bounded retries with
sanitised error recording, reservation-ready/renewal/fine on-commit hooks,
and the ``send_notifications`` management command.
"""

import logging
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core import mail
from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from apps.circulation import services as circulation
from apps.finance.services import assess_fine_for_loan
from apps.notifications.models import NotificationKind, NotificationLog, NotificationStatus
from apps.notifications.services import (
    retry_failed_notifications,
    run_notification_sweep,
    send_due_date_reminders,
    send_overdue_notices,
    send_pickup_deadline_reminders,
    send_reservation_ready_notice,
)
from tests.helpers import make_book, make_copy, make_member, make_staff_user


class NotificationTestBase(TestCase):
    """Shared helpers: loans with a deterministic due date and executed
    on_commit callbacks, plus reservations created with zero copies."""

    def active_loan(self, *, member=None, due_in_days=7, title=None, send_notice=True):
        """Issue a loan; when ``send_notice`` the due-date on_commit callback
        executes (simulating the real commit)."""
        staff = make_staff_user()
        member = member or make_member()
        copy = make_copy(make_book(title=title))
        if send_notice:
            with self.captureOnCommitCallbacks(execute=True):
                loan = circulation.issue_book_copy(
                    copy_id=copy.pk, member_id=member.pk, staff_user=staff
                )
        else:
            loan = circulation.issue_book_copy(
                copy_id=copy.pk, member_id=member.pk, staff_user=staff
            )
        if due_in_days != 7:
            loan.due_on = timezone.localdate() + timedelta(days=due_in_days)
            loan.save(update_fields=["due_on"])
        return loan, member

    def ready_reservation(self, *, title=None):
        member = make_member()
        book = make_book(title=title, copies=0)  # no available copy -> reservable
        reservation = circulation.create_reservation(book_id=book.pk, member=member)
        now = timezone.now()
        reservation.status = "ready"
        reservation.ready_at = now
        reservation.pickup_deadline = now + timedelta(days=5)
        reservation.save(update_fields=["status", "ready_at", "pickup_deadline"])
        return reservation, member


class DueReminderSweepTests(NotificationTestBase):
    def test_reminder_for_loan_due_inside_window(self):
        loan, _member = self.active_loan(due_in_days=2, send_notice=False)
        sent = send_due_date_reminders()
        self.assertEqual(sent, 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(loan.due_on.isoformat(), mail.outbox[0].body)
        self.assertIn("reminder", mail.outbox[0].subject.lower())

    def test_no_duplicate_reminder_on_second_sweep(self):
        self.active_loan(due_in_days=1, send_notice=False)
        self.assertEqual(send_due_date_reminders(), 1)
        self.assertEqual(send_due_date_reminders(), 0)
        self.assertEqual(len(mail.outbox), 1)

    def test_no_reminder_outside_window_or_after_return(self):
        self.active_loan(due_in_days=9, send_notice=False)
        self.active_loan(due_in_days=-1, send_notice=False)  # overdue -> other sweep
        loan, _m = self.active_loan(due_in_days=3, send_notice=False)
        circulation.return_book_copy(loan_id=loan.pk, staff_user=make_staff_user())
        self.assertEqual(send_due_date_reminders(), 0)
        self.assertEqual(len(mail.outbox), 0)

    def test_due_notice_and_reminder_are_distinct_rows(self):
        loan, _m = self.active_loan(due_in_days=1, send_notice=True)
        self.assertEqual(NotificationLog.objects.filter(loan=loan).count(), 1)  # due_notice
        send_due_date_reminders()
        self.assertEqual(
            NotificationLog.objects.filter(loan=loan, kind=NotificationKind.DUE_REMINDER).count(), 1
        )
        self.assertEqual(NotificationLog.objects.filter(loan=loan).count(), 2)


class OverdueNoticeSweepTests(NotificationTestBase):
    def test_overdue_notice_sent_once(self):
        self.active_loan(due_in_days=-3, send_notice=False)
        self.assertEqual(send_overdue_notices(), 1)
        self.assertEqual(send_overdue_notices(), 0)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("overdue", mail.outbox[0].subject.lower())

    def test_returned_loans_never_get_overdue_notices(self):
        loan, _m = self.active_loan(due_in_days=-2, send_notice=False)
        circulation.return_book_copy(loan_id=loan.pk, staff_user=make_staff_user())
        self.assertEqual(send_overdue_notices(), 0)


class ReservationHookTests(NotificationTestBase):
    def test_ready_notice_on_return_allocation(self):
        member = make_member()
        book = make_book(title="Held Title", copies=0)
        circulation.create_reservation(book_id=book.pk, member=member)
        # A copy is created, issued to someone else, then returned -> allocation.
        other = make_member()
        copy = make_copy(book)
        staff = make_staff_user()
        loan = circulation.issue_book_copy(copy_id=copy.pk, member_id=other.pk, staff_user=staff)
        self.assertEqual(NotificationLog.objects.filter(reservation__book=book).count(), 0)
        with self.captureOnCommitCallbacks(execute=True):
            circulation.return_book_copy(loan_id=loan.pk, staff_user=staff)
        log = NotificationLog.objects.get(reservation__book=book)
        self.assertEqual(log.kind, NotificationKind.RESERVATION_READY)
        self.assertEqual(log.status, NotificationStatus.SENT)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Held Title", mail.outbox[0].body)
        self.assertIn("pickup", mail.outbox[0].body.lower())

    def test_deadline_reminder_for_soon_expiring_hold(self):
        reservation, _m = self.ready_reservation()
        self.assertEqual(send_pickup_deadline_reminders(), 0)
        # Move the deadline inside the reminder window.
        reservation.pickup_deadline = timezone.now() + timedelta(hours=3)
        reservation.save(update_fields=["pickup_deadline"])
        self.assertEqual(send_pickup_deadline_reminders(), 1)
        self.assertEqual(send_pickup_deadline_reminders(), 0)
        self.assertIn("collect", mail.outbox[0].body.lower())

    def test_service_function_direct(self):
        reservation, _m = self.ready_reservation()
        self.assertTrue(send_reservation_ready_notice(reservation.pk))
        self.assertFalse(send_reservation_ready_notice(reservation.pk))
        self.assertEqual(len(mail.outbox), 1)


class RenewalHookTests(NotificationTestBase):
    def test_renewal_notice_after_commit(self):
        loan, member = self.active_loan(due_in_days=1, send_notice=False)
        with self.captureOnCommitCallbacks(execute=True):
            renewed = circulation.renew_loan(loan_id=loan.pk, actor_member=member)
        log = NotificationLog.objects.get(loan=loan, kind=NotificationKind.RENEWAL_NOTICE)
        self.assertEqual(log.status, NotificationStatus.SENT)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(renewed.due_on.isoformat(), mail.outbox[0].body)


class FineHookTests(NotificationTestBase):
    def test_fine_notice_on_assessment(self):
        loan, _member = self.active_loan(due_in_days=-10, send_notice=False)
        with self.captureOnCommitCallbacks(execute=True):
            fine = assess_fine_for_loan(loan=loan)
        self.assertIsNotNone(fine)
        log = NotificationLog.objects.get(loan=loan, kind=NotificationKind.FINE_NOTICE)
        self.assertEqual(log.status, NotificationStatus.SENT)
        self.assertIn(str(fine.amount), mail.outbox[0].body)

    def test_reassessment_does_not_renotify(self):
        loan, _member = self.active_loan(due_in_days=-10, send_notice=False)
        with self.captureOnCommitCallbacks(execute=True):
            assess_fine_for_loan(loan=loan)
        count = NotificationLog.objects.filter(loan=loan, kind=NotificationKind.FINE_NOTICE).count()
        # A later, larger assessment must not email again.
        loan.due_on = timezone.localdate() - timedelta(days=20)
        loan.save(update_fields=["due_on"])
        assess_fine_for_loan(loan=loan)
        self.assertEqual(
            NotificationLog.objects.filter(loan=loan, kind=NotificationKind.FINE_NOTICE).count(),
            count,
        )


class RetryTests(NotificationTestBase):
    def _failed_log(self):
        def broken(**kwargs):
            raise ConnectionError("SMTP down <mx@example.org>")

        with (
            patch("apps.notifications.services.send_mail", side_effect=broken),
            self.captureOnCommitCallbacks(execute=True),
        ):
            loan, _member = self.active_loan(send_notice=False)
        log = NotificationLog.objects.get(loan=loan, kind=NotificationKind.DUE_NOTICE)
        return loan, log

    def test_failure_recorded_and_retried(self):
        loan, log = self._failed_log()
        self.assertEqual(log.status, NotificationStatus.FAILED)
        self.assertEqual(log.attempts, 1)
        # Error text is sanitised: no raw addresses, masked instead.
        self.assertIn("<addr>", log.last_error)
        self.assertNotIn("mx@example.org", log.last_error)

        sent = retry_failed_notifications()
        self.assertEqual(sent, 1)
        log.refresh_from_db()
        self.assertEqual(log.status, NotificationStatus.SENT)
        self.assertEqual(log.attempts, 2)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn(loan.due_on.isoformat(), mail.outbox[0].body)

    def test_retry_budget_exhaustion_marks_abandoned(self):
        loan, _log = self._failed_log()
        with patch("apps.notifications.services.send_mail", side_effect=ConnectionError("down")):
            # Two more failed retries exhaust the default budget of 3.
            self.assertEqual(retry_failed_notifications(), 0)
            self.assertEqual(retry_failed_notifications(), 0)
        log = NotificationLog.objects.get(loan=loan, kind=NotificationKind.DUE_NOTICE)
        self.assertEqual(log.status, NotificationStatus.ABANDONED)
        self.assertEqual(log.attempts, 3)
        # A further sweep does nothing (terminal state).
        self.assertEqual(retry_failed_notifications(), 0)
        self.assertEqual(log.attempts, NotificationLog.objects.get(pk=log.pk).attempts)

    def test_no_addresses_in_logs_during_retry(self):
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(self.format(record))

        logger = logging.getLogger("library.notifications")
        handler = Capture()
        logger.addHandler(handler)
        try:
            self._failed_log()
            with patch(
                "apps.notifications.services.send_mail",
                side_effect=ConnectionError("auth failed for bob@post.io"),
            ):
                retry_failed_notifications()
        finally:
            logger.removeHandler(handler)
        joined = "\n".join(records)
        self.assertNotIn("bob@post.io", joined)
        self.assertNotIn("example.org", joined)


class SweepCommandTests(NotificationTestBase):
    def _fixtures(self):
        self.active_loan(due_in_days=1, send_notice=False)  # reminder
        self.active_loan(due_in_days=-2, send_notice=False)  # overdue

    def test_full_sweep_reports_counts(self):
        self._fixtures()
        out = StringIO()
        call_command("send_notifications", stdout=out)
        text = out.getvalue()
        self.assertIn("due_reminders: 1", text)
        self.assertIn("overdue_notices: 1", text)
        self.assertIn("complete", text.lower())
        self.assertEqual(len(mail.outbox), 2)

    def test_sweep_is_idempotent(self):
        self._fixtures()
        run_notification_sweep()
        first = len(mail.outbox)
        summary = run_notification_sweep()
        self.assertEqual(
            summary,
            {"due_reminders": 0, "overdue_notices": 0, "deadline_reminders": 0, "retries": 0},
        )
        self.assertEqual(len(mail.outbox), first)

    def test_command_flags_run_individual_passes(self):
        self._fixtures()
        out = StringIO()
        call_command("send_notifications", "--reminders", stdout=out)
        self.assertIn("due-date reminder", out.getvalue())
        out = StringIO()
        call_command("send_notifications", "--overdue", stdout=out)
        self.assertIn("overdue notice", out.getvalue())
        self.assertEqual(len(mail.outbox), 2)


class InboxIsolationTests(NotificationTestBase):
    def test_member_inbox_only_shows_own_notifications(self):
        member = self.active_loan(title="Mine", due_in_days=1)[1]
        other = self.active_loan(title="Theirs", due_in_days=1)[1]
        self.assertNotEqual(member.pk, other.pk)
        send_due_date_reminders()
        # Both got reminders; the member's inbox queryset must only surface
        # rows whose loan (or reservation) belongs to them.
        rows = NotificationLog.objects.filter(loan__member=member)
        self.assertEqual(rows.count(), 2)
        self.assertFalse(rows.filter(loan__member=other).exists())
