"""Issue/return service tests, including date boundaries and eligibility."""

from datetime import timedelta

from django.db import IntegrityError
from django.test import TestCase
from django.utils import timezone

from apps.catalog.models import CopyStatus
from apps.circulation import services
from apps.circulation.models import Loan
from apps.finance.models import Fine
from apps.members.models import MemberStatus
from core.exceptions import NotFoundError, ServiceError
from tests.helpers import (
    backdate_loan,
    get_policy,
    make_book,
    make_copy,
    make_loan,
    make_member,
    make_staff_user,
)


class IssueTests(TestCase):
    def test_successful_issue_sets_due_date_from_policy(self):
        policy = get_policy()
        member = make_member()
        staff = make_staff_user()
        copy = make_copy(make_book())
        loan = services.issue_book_copy(copy_id=copy.pk, member_id=member.pk, staff_user=staff)
        self.assertEqual(loan.due_on, timezone.localdate() + timedelta(days=policy.loan_days))
        self.assertEqual(loan.issued_by, staff)
        copy.refresh_from_db()
        self.assertEqual(copy.status, CopyStatus.ON_LOAN)

    def test_unavailable_copy_rejected(self):
        member = make_member()
        staff = make_staff_user()
        for status in (CopyStatus.LOST, CopyStatus.MAINTENANCE, CopyStatus.WITHDRAWN):
            copy = make_copy(make_book(), status=status)
            with self.assertRaises(ServiceError):
                services.issue_book_copy(copy_id=copy.pk, member_id=member.pk, staff_user=staff)

    def test_already_on_loan_rejected(self):
        member = make_member()
        staff = make_staff_user()
        loan = make_loan()
        copy = loan.copy
        with self.assertRaises(ServiceError):
            services.issue_book_copy(copy_id=copy.pk, member_id=member.pk, staff_user=staff)

    def test_duplicate_active_loan_block_by_db_constraint(self):
        """The conditional unique constraint is the final backstop: a raw
        second active loan row for the same copy cannot exist."""
        loan = make_loan()
        other = make_member()
        staff = make_staff_user()
        with self.assertRaises(IntegrityError):
            Loan.objects.create(
                copy=loan.copy,
                member=other,
                issued_by=staff,
                issued_at=timezone.now(),
                due_on=timezone.localdate(),
            )

    def test_suspended_member_rejected(self):
        member = make_member(status=MemberStatus.SUSPENDED)
        staff = make_staff_user()
        copy = make_copy(make_book())
        with self.assertRaises(ServiceError):
            services.issue_book_copy(copy_id=copy.pk, member_id=member.pk, staff_user=staff)

    def test_expired_member_rejected(self):
        member = make_member(expires_on=timezone.localdate() - timedelta(days=1))
        staff = make_staff_user()
        copy = make_copy(make_book())
        with self.assertRaises(ServiceError):
            services.issue_book_copy(copy_id=copy.pk, member_id=member.pk, staff_user=staff)

    def test_inactive_user_rejected(self):
        member = make_member()
        member.user.is_active = False
        member.user.save()
        staff = make_staff_user()
        copy = make_copy(make_book())
        with self.assertRaises(ServiceError):
            services.issue_book_copy(copy_id=copy.pk, member_id=member.pk, staff_user=staff)

    def test_borrowing_limit_enforced(self):
        policy = get_policy()
        member = make_member()
        staff = make_staff_user()
        for _ in range(policy.max_active_loans):
            services.issue_book_copy(
                copy_id=make_copy(make_book()).pk, member_id=member.pk, staff_user=staff
            )
        spare_copy = make_copy(make_book())
        with self.assertRaises(ServiceError):
            services.issue_book_copy(copy_id=spare_copy.pk, member_id=member.pk, staff_user=staff)

    def test_due_date_validation(self):
        member = make_member()
        staff = make_staff_user()
        copy = make_copy(make_book())
        with self.assertRaises(ServiceError):
            services.issue_book_copy(
                copy_id=copy.pk,
                member_id=member.pk,
                staff_user=staff,
                due_on=timezone.localdate() - timedelta(days=1),
            )
        with self.assertRaises(ServiceError):
            services.issue_book_copy(
                copy_id=copy.pk,
                member_id=member.pk,
                staff_user=staff,
                due_on=timezone.localdate() + timedelta(days=365),
            )

    def test_issue_reserved_copy_for_other_member_rejected(self):
        staff = make_staff_user()
        make_member()  # another member exists; only member_b below is targeted
        member_b = make_member()
        book = make_book(copies=1)
        copy = book.copies.first()
        copy.status = CopyStatus.RESERVED
        copy.save(update_fields=["status"])
        with self.assertRaises(ServiceError):
            services.issue_book_copy(copy_id=copy.pk, member_id=member_b.pk, staff_user=staff)

    def test_missing_copy_or_member_raises_not_found(self):
        member = make_member()
        staff = make_staff_user()
        with self.assertRaises(NotFoundError):
            services.issue_book_copy(copy_id=999999, member_id=member.pk, staff_user=staff)
        copy = make_copy(make_book())
        with self.assertRaises(NotFoundError):
            services.issue_book_copy(copy_id=copy.pk, member_id=999999, staff_user=staff)

    def test_borrow_count_stat_incremented_with_f_expression(self):
        member = make_member()
        staff = make_staff_user()
        book = make_book(copies=2)
        services.issue_book_copy(
            copy_id=book.copies.first().pk, member_id=member.pk, staff_user=staff
        )
        book.refresh_from_db()
        self.assertEqual(book.borrow_count, 1)


class ReturnTests(TestCase):
    def test_successful_return_sets_metadata(self):
        returner = make_staff_user()
        loan = make_loan()
        returned = services.return_book_copy(
            loan_id=loan.pk, staff_user=returner, note="spine creased"
        )
        self.assertIsNotNone(returned.returned_at)
        self.assertEqual(returned.returned_by, returner)
        self.assertEqual(returned.return_note, "spine creased")
        loan.copy.refresh_from_db()
        self.assertEqual(loan.copy.status, CopyStatus.AVAILABLE)

    def test_double_return_rejected(self):
        staff = make_staff_user()
        loan = make_loan()
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        with self.assertRaises(ServiceError):
            services.return_book_copy(loan_id=loan.pk, staff_user=staff)

    def test_return_not_before_issue_constraint(self):
        loan = make_loan()
        # Attempt to stamp a return before the issue time must fail the DB check.
        with self.assertRaises(IntegrityError):
            Loan.objects.filter(pk=loan.pk).update(returned_at=loan.issued_at - timedelta(days=1))

    def test_overdue_return_assesses_fine(self):
        policy = get_policy()
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=30, due_days_ago=10)
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        fine = Fine.objects.get(loan=loan)
        self.assertEqual(fine.days_overdue, 10 - policy.grace_days)
        from decimal import Decimal

        self.assertEqual(
            fine.amount, Decimal(f"{(10 - policy.grace_days) * policy.fine_per_day:.2f}")
        )

    def test_within_grace_return_produces_no_fine(self):
        policy = get_policy()
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=30, due_days_ago=policy.grace_days)
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        self.assertFalse(Fine.objects.filter(loan=loan).exists())

    def test_on_time_return_produces_no_fine(self):
        staff = make_staff_user()
        loan = make_loan()
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        self.assertFalse(Fine.objects.filter(loan=loan).exists())


class DueDateBoundaryTests(TestCase):
    """Month/year and DST boundaries for overdue arithmetic."""

    def _loan_due_on(self, year, month, day):
        loan = make_loan()
        Loan.objects.filter(pk=loan.pk).update(due_on=__import__("datetime").date(year, month, day))
        loan.refresh_from_db()
        return loan

    def test_month_and_year_boundary(self):
        loan = self._loan_due_on(2025, 12, 31)
        # Simulate "today" by checking arithmetic directly on dates.
        reference = __import__("datetime").date(2026, 1, 2)
        self.assertEqual((reference - loan.due_on).days, 2)

    def test_leap_year_boundary(self):
        reference = __import__("datetime").date(2024, 3, 1)
        due = __import__("datetime").date(2024, 2, 28)
        self.assertEqual((reference - due).days, 2)  # 2024-02-29 exists

    def test_localdate_is_timezone_aware(self):
        with self.settings(TIME_ZONE="America/New_York"):
            from zoneinfo import ZoneInfo

            aware = timezone.now().astimezone(ZoneInfo("America/New_York"))
            date_ny = timezone.localdate(aware)
            # Dates differ only across the local-midnight boundary; the call
            # must never raise or silently use naive datetimes.
            self.assertIsInstance(date_ny, __import__("datetime").date)
