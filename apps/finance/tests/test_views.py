"""Finance view tests: staff-only pages, payment posting, ledger actions."""

from decimal import Decimal

from django.test import TestCase
from django.urls import reverse

from apps.circulation import services as circulation
from apps.finance import services as finance_services
from apps.finance.models import Fine, Payment
from tests.helpers import backdate_loan, make_loan, make_staff_user, make_user


def _fined_loan():
    staff = make_staff_user()
    loan = make_loan()
    backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
    circulation.return_book_copy(loan_id=loan.pk, staff_user=staff)
    return Fine.objects.get(loan=loan), staff


class FineViewsPermissionTests(TestCase):
    def test_member_cannot_open_fine_pages(self):
        self.client.force_login(make_user())
        for name in ("fines",):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_staff_can_list_and_view(self):
        fine, _staff = _fined_loan()
        self.client.force_login(make_staff_user())
        self.assertEqual(self.client.get(reverse("fines")).status_code, 200)
        response = self.client.get(reverse("fine-detail", kwargs={"pk": fine.pk}))
        self.assertContains(response, f"{fine.amount}")

    def test_assess_is_post_only(self):
        self.client.force_login(make_staff_user())
        self.assertEqual(self.client.get(reverse("fines-assess")).status_code, 405)


class PaymentViewTests(TestCase):
    def test_record_payment_via_view(self):
        fine, _staff = _fined_loan()
        staff = make_staff_user()
        self.client.force_login(staff)
        response = self.client.post(
            reverse("fine-pay", kwargs={"pk": fine.pk}),
            data={
                "amount": "1.00",
                "method": "cash",
                "reference": "R-001",
                "submission_token": "00000000-0000-0000-0000-000000000001",
            },
            follow=True,
        )
        self.assertTrue(Payment.objects.filter(fine=fine).exists())
        payment = Payment.objects.get(fine=fine)
        self.assertRedirects(response, reverse("payment-receipt", kwargs={"pk": payment.pk}))

    def test_duplicate_submission_via_view_ignored(self):
        fine, _staff = _fined_loan()
        staff = make_staff_user()
        self.client.force_login(staff)
        token = "00000000-0000-0000-0000-0000000000ff"
        self.client.post(
            reverse("fine-pay", kwargs={"pk": fine.pk}),
            data={"amount": "1.00", "method": "cash", "submission_token": token},
        )
        self.client.post(
            reverse("fine-pay", kwargs={"pk": fine.pk}),
            data={"amount": "1.00", "method": "cash", "submission_token": token},
        )
        self.assertEqual(Payment.objects.filter(fine=fine, is_reversal=False).count(), 1)

    def test_overpayment_via_view_rejected(self):
        fine, _staff = _fined_loan()
        staff = make_staff_user()
        self.client.force_login(staff)
        response = self.client.post(
            reverse("fine-pay", kwargs={"pk": fine.pk}),
            data={"amount": "999.00", "method": "cash", "submission_token": ""},
            follow=True,
        )
        self.assertContains(response, "exceeds the outstanding balance")
        self.assertFalse(Payment.objects.filter(fine=fine).exists())

    def test_receipt_view(self):
        fine, _staff = _fined_loan()
        staff = make_staff_user()
        self.client.force_login(staff)
        payment, _ = finance_services.record_fine_payment(
            fine=fine, amount=Decimal("1.00"), method="cash", staff_user=staff
        )
        response = self.client.get(reverse("payment-receipt", kwargs={"pk": payment.pk}))
        self.assertContains(response, "Payment receipt")
        self.assertContains(response, str(payment.amount))

    def test_reverse_via_view_keeps_ledger(self):
        fine, _staff = _fined_loan()
        staff = make_staff_user()
        self.client.force_login(staff)
        payment, _ = finance_services.record_fine_payment(
            fine=fine, amount=Decimal("1.00"), method="cash", staff_user=staff
        )
        self.client.post(
            reverse("payment-reverse", kwargs={"pk": payment.pk}),
            data={"reason": "posted to wrong member"},
            follow=True,
        )
        fine.refresh_from_db()
        self.assertEqual(Payment.objects.filter(fine=fine).count(), 2)
        self.assertEqual(Payment.objects.filter(fine=fine, is_reversal=True).count(), 1)

    def test_member_cannot_post_payment(self):
        fine, _staff = _fined_loan()
        self.client.force_login(make_user())
        response = self.client.post(
            reverse("fine-pay", kwargs={"pk": fine.pk}),
            data={"amount": "1.00", "method": "cash", "submission_token": ""},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Payment.objects.filter(fine=fine).exists())
