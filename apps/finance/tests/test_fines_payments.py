"""Fine computation, payment ledger rules, reversals, voiding, policy config."""

from datetime import date
from decimal import Decimal

from django.db import IntegrityError
from django.test import TestCase

from apps.circulation import services as circulation
from apps.finance import services
from apps.finance.models import Fine, FineStatus, LibraryPolicy, Payment
from core.exceptions import ServiceError
from tests.helpers import (
    backdate_loan,
    get_policy,
    make_loan,
    make_member,
    make_staff_user,
)


class PolicyTests(TestCase):
    def test_default_policy_seeded_and_single_active(self):
        policy = get_policy()
        self.assertTrue(policy.is_active)
        self.assertEqual(LibraryPolicy.objects.filter(is_active=True).count(), 1)

    def test_policy_values_editable(self):
        policy = get_policy()
        policy.fine_per_day = Decimal("1.25")
        policy.loan_days = 14
        policy.save()
        self.assertEqual(services.get_active_policy().fine_per_day, Decimal("1.25"))

    def test_second_active_policy_rejected_by_constraint(self):
        with self.assertRaises(IntegrityError):
            LibraryPolicy.objects.create(
                name="Second", is_active=True, fine_per_day=Decimal("1.00")
            )

    def test_policy_sample_values_are_labelled(self):
        """Sample-value labelling must be visible in the admin help texts."""
        for field_name in ("loan_days", "grace_days", "fine_per_day", "max_active_loans"):
            help_text = LibraryPolicy._meta.get_field(field_name).help_text
            self.assertIn("SAMPLE VALUE", help_text, field_name)


class FineComputationTests(TestCase):
    def test_exact_boundary_day_counts(self):
        policy = get_policy()  # grace 3, rate 0.50
        cases = [
            (date(2026, 1, 1), date(2026, 1, 4), 0),  # within grace
            (date(2026, 1, 1), date(2026, 1, 5), 1),  # first chargeable day
            (date(2025, 12, 31), date(2026, 1, 5), 2),  # month/year boundary: 5 days late - 3 grace
            (date(2025, 12, 1), date(2025, 12, 31), 27),
        ]
        for due_on, as_of, expected_days in cases:
            days, amount = services.compute_fine_amount(
                due_on=due_on, as_of_date=as_of, policy=policy
            )
            self.assertEqual(days, expected_days, f"{due_on} → {as_of}")
            self.assertEqual(amount, Decimal(f"{expected_days * 0.50:.2f}"))

    def test_zero_rate_policy_not_allowed(self):
        with self.assertRaises(IntegrityError):
            LibraryPolicy.objects.create(name="Free", is_active=False, fine_per_day=Decimal("0.00"))

    def test_assessment_frozen_after_first_payment(self):
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        services.assess_fine_for_loan(loan=loan, assessed_by=staff)
        fine = Fine.objects.get(loan=loan)
        services.record_fine_payment(
            fine=fine, amount=Decimal("0.50"), method="cash", staff_user=staff
        )
        # Loan gets even more overdue; assessment must NOT retroactively change it.
        backdate_loan(loan, issued_days_ago=60, due_days_ago=30)
        result = services.assess_fine_for_loan(loan=loan, assessed_by=staff)
        fine.refresh_from_db()
        self.assertEqual(result, fine)
        self.assertEqual(fine.amount, Decimal("3.50"))  # unchanged

    def test_reassessment_increases_amount_before_payments(self):
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        services.assess_fine_for_loan(loan=loan, assessed_by=staff)
        fine = Fine.objects.get(loan=loan)
        self.assertEqual(fine.amount, Decimal("3.50"))
        backdate_loan(loan, issued_days_ago=60, due_days_ago=30)
        services.assess_fine_for_loan(loan=loan, assessed_by=staff)
        fine.refresh_from_db()
        self.assertEqual(fine.amount, Decimal("13.50"))


class PaymentTests(TestCase):
    def _fined_loan(self, *, due_days_ago=10):
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=due_days_ago)
        circulation.return_book_copy(loan_id=loan.pk, staff_user=staff)
        return Fine.objects.get(loan=loan), staff

    def test_partial_then_full_payment_updates_status(self):
        fine, staff = self._fined_loan()
        self.assertEqual(fine.status, FineStatus.OUTSTANDING)
        services.record_fine_payment(
            fine=fine, amount=Decimal("1.00"), method="cash", staff_user=staff
        )
        fine.refresh_from_db()
        self.assertEqual(fine.status, FineStatus.PARTIALLY_PAID)
        services.record_fine_payment(
            fine=fine, amount=fine.outstanding_amount(), method="card", staff_user=staff
        )
        fine.refresh_from_db()
        self.assertEqual(fine.status, FineStatus.PAID)
        self.assertEqual(fine.outstanding_amount(), Decimal("0"))

    def test_overpayment_rejected(self):
        fine, staff = self._fined_loan()
        with self.assertRaises(ServiceError):
            services.record_fine_payment(
                fine=fine, amount=fine.amount + Decimal("0.01"), method="cash", staff_user=staff
            )

    def test_negative_and_zero_rejected(self):
        fine, staff = self._fined_loan()
        for bad in (Decimal("0"), Decimal("-1.00")):
            with self.assertRaises(ServiceError):
                services.record_fine_payment(fine=fine, amount=bad, method="cash", staff_user=staff)

    def test_duplicate_submission_token_returns_original(self):
        import uuid

        fine, staff = self._fined_loan()
        token = uuid.uuid4()
        first, created1 = services.record_fine_payment(
            fine=fine,
            amount=Decimal("1.00"),
            method="cash",
            staff_user=staff,
            submission_token=token,
        )
        second, created2 = services.record_fine_payment(
            fine=fine,
            amount=Decimal("1.00"),
            method="cash",
            staff_user=staff,
            submission_token=token,
        )
        self.assertTrue(created1)
        self.assertFalse(created2)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(fine.payments.filter(is_reversal=False).count(), 1)

    def test_simultaneous_duplicate_token_submit_returns_original(self):
        """Regression (external review): the pre-lock token check races for
        truly simultaneous submissions. Simulate the loser by mocking the
        INSERT to raise the unique-constraint IntegrityError after the
        winner's row exists — the loser must return the winner's payment
        idempotently, not surface a 500.
        """
        import uuid
        from unittest.mock import patch

        from django.db import IntegrityError

        fine, staff = self._fined_loan()
        token = uuid.uuid4()
        winner, created = services.record_fine_payment(
            fine=fine,
            amount=Decimal("1.00"),
            method="cash",
            staff_user=staff,
            submission_token=token,
        )
        self.assertTrue(created)

        def racing_create(**kwargs):
            raise IntegrityError("UNIQUE constraint failed: finance_payment.submission_token")

        with patch("apps.finance.services.Payment.objects.create", side_effect=racing_create):
            loser, created2 = services.record_fine_payment(
                fine=fine,
                amount=Decimal("1.00"),
                method="cash",
                staff_user=staff,
                submission_token=token,
            )
        self.assertFalse(created2)
        self.assertEqual(loser.pk, winner.pk)
        # Exactly one charge stands.
        self.assertEqual(fine.payments.filter(is_reversal=False).count(), 1)

    def test_assessment_race_falls_back_to_existing_fine(self):
        """Regression (external review): two concurrent assessments of one
        loan — the loser of the OneToOne create race must adopt the winner's
        fine and continue into the update path, not raise IntegrityError.
        """
        from unittest.mock import patch

        from django.db import IntegrityError

        loan = make_loan()
        backdate_loan(loan, issued_days_ago=30, due_days_ago=5)
        staff = make_staff_user()
        winner = services.assess_fine_for_loan(loan=loan, assessed_by=staff)

        def racing_create(**kwargs):
            raise IntegrityError("UNIQUE constraint failed: finance_fine.loan_id")

        with patch("apps.finance.services.Fine.objects.create", side_effect=racing_create):
            loser = services.assess_fine_for_loan(loan=loan, assessed_by=staff)
        self.assertEqual(loser.pk, winner.pk)
        self.assertEqual(Fine.objects.filter(loan=loan).count(), 1)

    def test_member_outstanding_total_matches_per_fine_derivation(self):
        """The single-query aggregate must agree with the per-fine derived
        balances (including reversals, partial payments and voided fines)."""
        member = make_member()
        loan1 = make_loan(member=member)
        backdate_loan(loan1, issued_days_ago=30, due_days_ago=10)
        fine1 = services.assess_fine_for_loan(loan=loan1)
        services.record_fine_payment(
            fine=fine1, amount="1.00", method="cash", staff_user=make_staff_user()
        )

        loan2 = make_loan(member=member)
        backdate_loan(loan2, issued_days_ago=30, due_days_ago=8)
        fine2 = services.assess_fine_for_loan(loan=loan2)  # fully outstanding

        loan3 = make_loan(member=member)
        backdate_loan(loan3, issued_days_ago=30, due_days_ago=6)
        fine3 = services.assess_fine_for_loan(loan=loan3)
        services.void_fine(fine=fine3, reason="test void", staff_user=make_staff_user())

        # refresh: void_fine mutated a freshly fetched row, not this instance
        for fine in (fine1, fine2, fine3):
            fine.refresh_from_db()
        expected = (
            fine1.outstanding_amount() + fine2.outstanding_amount() + fine3.outstanding_amount()
        )
        self.assertEqual(services.member_outstanding_total(member), expected)

    def test_member_outstanding_total_is_zero_without_fines(self):
        self.assertEqual(services.member_outstanding_total(make_member()), Decimal("0"))

    def test_concurrent_payment_amounts_cannot_overpay(self):
        """Sequential double-post attempts through the service must refuse the
        second when only less remains outstanding."""
        fine, staff = self._fined_loan()
        services.record_fine_payment(fine=fine, amount=fine.amount, method="cash", staff_user=staff)
        with self.assertRaises(ServiceError):
            services.record_fine_payment(
                fine=fine, amount=Decimal("0.01"), method="cash", staff_user=staff
            )


class ReversalTests(TestCase):
    def _paid_fine(self):
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        circulation.return_book_copy(loan_id=loan.pk, staff_user=staff)
        fine = Fine.objects.get(loan=loan)
        payment, _ = services.record_fine_payment(
            fine=fine, amount=fine.amount, method="cash", staff_user=staff
        )
        return fine, payment, staff

    def test_reversal_appends_ledger_entry(self):
        fine, payment, staff = self._paid_fine()
        reversal = services.reverse_payment(payment=payment, reason="mischarge", staff_user=staff)
        fine.refresh_from_db()
        self.assertTrue(reversal.is_reversal)
        self.assertEqual(reversal.amount, payment.amount)
        self.assertEqual(reversal.reverses, payment)
        self.assertEqual(fine.status, FineStatus.OUTSTANDING)
        # Ledger keeps history: 2 rows, original untouched.
        self.assertEqual(fine.payments.count(), 2)
        payment.refresh_from_db()
        self.assertEqual(payment.amount, reversal.amount)

    def test_cannot_reverse_twice(self):
        fine, payment, staff = self._paid_fine()
        services.reverse_payment(payment=payment, reason="first", staff_user=staff)
        with self.assertRaises(ServiceError):
            services.reverse_payment(payment=payment, reason="second", staff_user=staff)

    def test_cannot_reverse_a_reversal(self):
        fine, payment, staff = self._paid_fine()
        reversal = services.reverse_payment(payment=payment, reason="x", staff_user=staff)
        with self.assertRaises(ServiceError):
            services.reverse_payment(payment=reversal, reason="y", staff_user=staff)

    def test_reversal_requires_reason(self):
        fine, payment, staff = self._paid_fine()
        with self.assertRaises(ServiceError):
            services.reverse_payment(payment=payment, reason="", staff_user=staff)


class VoidTests(TestCase):
    def test_void_unpaid_fine(self):
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        fine = services.assess_fine_for_loan(loan=loan, assessed_by=staff)
        services.void_fine(fine=fine, reason="waived by director", staff_user=staff)
        fine.refresh_from_db()
        self.assertEqual(fine.status, FineStatus.VOIDED)
        self.assertEqual(fine.outstanding_amount(), Decimal("0"))
        self.assertEqual(fine.voided_by, staff)

    def test_cannot_void_fine_with_payments(self):
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        circulation.return_book_copy(loan_id=loan.pk, staff_user=staff)
        fine = Fine.objects.get(loan=loan)
        services.record_fine_payment(
            fine=fine, amount=Decimal("0.50"), method="cash", staff_user=staff
        )
        with self.assertRaises(ServiceError):
            services.void_fine(fine=fine, reason="oops", staff_user=staff)

    def test_void_is_idempotent(self):
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        fine = services.assess_fine_for_loan(loan=loan, assessed_by=staff)
        services.void_fine(fine=fine, reason="once", staff_user=staff)
        services.void_fine(fine=fine, reason="twice", staff_user=staff)
        fine.refresh_from_db()
        self.assertEqual(fine.status, FineStatus.VOIDED)


class PaymentModelConstraintsTests(TestCase):
    def _fined(self):
        staff = make_staff_user()
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        fine = services.assess_fine_for_loan(loan=loan, assessed_by=staff)
        return fine, staff

    def test_db_rejects_negative_amount(self):
        fine, staff = self._fined()
        # bulk_create bypasses save()/full_clean so the DB constraint itself fires.
        with self.assertRaises(IntegrityError):
            Payment.objects.bulk_create(
                [Payment(fine=fine, amount=Decimal("-1"), recorded_by=staff)]
            )

    def test_db_rejects_reversal_without_target(self):
        fine, staff = self._fined()
        with self.assertRaises(IntegrityError):
            Payment.objects.bulk_create(
                [Payment(fine=fine, amount=Decimal("1"), is_reversal=True, recorded_by=staff)]
            )

    def test_payments_protected_from_fine_deletion(self):
        fine, staff = self._fined()
        services.record_fine_payment(
            fine=fine, amount=Decimal("1.00"), method="cash", staff_user=staff
        )
        from django.db.models import ProtectedError

        with self.assertRaises(ProtectedError):
            fine.delete()
