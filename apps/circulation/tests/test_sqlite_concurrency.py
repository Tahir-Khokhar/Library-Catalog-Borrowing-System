"""SQLite concurrency behaviour for business-critical operations.

These tests exercise REAL overlapping transactions across threads. SQLite
allows a single writer at a time; the services take the write lock as the
first statement of their transaction (``core.db_locks.lock_row``) and use a
bounded retry for residual lock errors (``retry_on_sqlite_lock``), so a
losing competitor must always surface as the normal, user-facing
``ServiceError`` — never a raw ``IntegrityError``/``OperationalError`` (HTTP
500) and never an invalid result (double return, overpayment, limit bypass).

They deliberately do NOT claim row-level-locking semantics beyond SQLite's
serialised-writer model; see docs/ARCHITECTURE.md for the documented
deployment assumptions.
"""

from __future__ import annotations

import threading
import uuid
from decimal import Decimal

from django.db import connection
from django.test import TransactionTestCase

from apps.circulation import services
from apps.circulation.models import Loan, Reservation
from apps.finance import services as finance
from apps.finance.models import Fine, LibraryPolicy
from tests.helpers import backdate_loan, make_book, make_loan, make_member, make_staff_user


def run_in_threads(targets: list) -> list:
    """Run callables in parallel threads, collecting (kind, payload) outcomes.

    ``kind`` is ``"ok"`` or the exception class name. Each thread uses its own
    database connection, which is closed afterwards so the test runner's
    teardown never hits a lingering lock.
    """
    outcomes: list = [None] * len(targets)

    def worker(index: int, fn):
        try:
            outcomes[index] = ("ok", fn())
        except Exception as exc:  # noqa: BLE001 - the outcome IS the test subject
            outcomes[index] = (type(exc).__name__, str(exc))
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i, fn)) for i, fn in enumerate(targets)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    return outcomes


def service_error_count(outcomes: list) -> int:
    return sum(1 for kind, _ in outcomes if kind == "ServiceError")


class CompetingIssueTests(TransactionTestCase):
    def test_two_threads_cannot_issue_the_same_copy(self):
        member_a = make_member()
        member_b = make_member()
        staff = make_staff_user()
        book = make_book(copies=1)
        copy = book.copies.first()

        outcomes = run_in_threads(
            [
                lambda: services.issue_book_copy(
                    copy_id=copy.pk, member_id=member_a.pk, staff_user=staff
                ),
                lambda: services.issue_book_copy(
                    copy_id=copy.pk, member_id=member_b.pk, staff_user=staff
                ),
            ]
        )

        self.assertEqual(Loan.objects.filter(copy=copy, returned_at__isnull=True).count(), 1)
        self.assertEqual(service_error_count(outcomes), 1)
        self.assertEqual(sum(1 for kind, _ in outcomes if kind == "ok"), 1)
        # No raw database errors may leak to callers.
        for kind, _ in outcomes:
            self.assertIn(kind, ("ok", "ServiceError"), outcomes)

    def test_threads_do_not_exceed_the_loan_limit(self):
        """Two threads racing for the member's final allowed loan slot must
        produce at most the policy limit — the stale loan-count read is
        re-validated because the loser retries on fresh state."""
        policy = LibraryPolicy.objects.filter(is_active=True).first()
        policy.max_active_loans = 1
        policy.save()

        member = make_member()
        staff = make_staff_user()
        book_a = make_book(copies=1)
        book_b = make_book(copies=1)

        outcomes = run_in_threads(
            [
                lambda: services.issue_book_copy(
                    copy_id=book_a.copies.first().pk, member_id=member.pk, staff_user=staff
                ),
                lambda: services.issue_book_copy(
                    copy_id=book_b.copies.first().pk, member_id=member.pk, staff_user=staff
                ),
            ]
        )

        self.assertLessEqual(
            Loan.objects.filter(member=member, returned_at__isnull=True).count(), 1
        )
        for kind, _ in outcomes:
            self.assertIn(kind, ("ok", "ServiceError"), outcomes)


class CompetingReturnTests(TransactionTestCase):
    def test_parallel_returns_cannot_double_return(self):
        staff_a = make_staff_user()
        staff_b = make_staff_user()
        loan = make_loan()

        outcomes = run_in_threads(
            [
                lambda: services.return_book_copy(loan_id=loan.pk, staff_user=staff_a),
                lambda: services.return_book_copy(loan_id=loan.pk, staff_user=staff_b),
            ]
        )

        loan.refresh_from_db()
        self.assertIsNotNone(loan.returned_at)
        self.assertEqual(service_error_count(outcomes), 1)
        for kind, _ in outcomes:
            self.assertIn(kind, ("ok", "ServiceError"), outcomes)


class CompetingPaymentTests(TransactionTestCase):
    def _overdue_fine(self) -> tuple[Fine, object]:
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        return Fine.objects.get(loan=loan), staff

    def test_parallel_payment_submissions_cannot_overpay(self):
        fine, staff = self._overdue_fine()
        recorded: list[Decimal] = []

        def pay():
            payment, created = finance.record_fine_payment(
                fine=fine,
                amount=Decimal("3.00"),
                method="cash",
                staff_user=staff,
                submission_token=uuid.uuid4(),
            )
            if created:
                recorded.append(payment.amount)
            return payment

        outcomes = run_in_threads([pay, pay])

        fine.refresh_from_db()
        self.assertLessEqual(fine.paid_amount(), fine.amount)
        self.assertEqual(sum(recorded, Decimal("0")), min(Decimal("3.00"), fine.amount))
        for kind, _ in outcomes:
            self.assertIn(kind, ("ok", "ServiceError"), outcomes)

    def test_duplicate_token_across_threads_yields_one_payment(self):
        fine, staff = self._overdue_fine()
        token = uuid.uuid4()
        payment_ids: list = []

        def pay():
            payment, _created = finance.record_fine_payment(
                fine=fine,
                amount=Decimal("1.00"),
                method="cash",
                staff_user=staff,
                submission_token=token,
            )
            payment_ids.append(payment.pk)
            return payment

        run_in_threads([pay, pay])

        self.assertEqual(len(set(payment_ids)), 1)
        self.assertEqual(fine.payments.filter(is_reversal=False).count(), 1)


class CompetingReservationTests(TransactionTestCase):
    def test_same_member_cannot_hold_two_active_reservations(self):
        book = make_book(copies=0)
        member = make_member()

        outcomes = run_in_threads(
            [
                lambda: services.create_reservation(book_id=book.pk, member=member),
                lambda: services.create_reservation(book_id=book.pk, member=member),
            ]
        )

        active = Reservation.objects.filter(
            book=book, member=member, status__in=["waiting", "ready"]
        )
        self.assertEqual(active.count(), 1)
        self.assertEqual(len(outcomes), 2)
        for kind, _ in outcomes:
            self.assertIn(kind, ("ok", "ServiceError"), outcomes)
