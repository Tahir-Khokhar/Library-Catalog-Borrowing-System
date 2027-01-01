"""Circulation view + management command tests: permissions and IDOR."""

from datetime import timedelta
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.circulation.models import Loan, Reservation, ReservationStatus
from tests.helpers import (
    backdate_loan,
    get_policy,
    make_book,
    make_loan,
    make_member,
    make_staff_user,
    make_user,
)


class StaffWorkflowPermissionTests(TestCase):
    def test_anonymous_cannot_access_staff_pages(self):
        for name in ("issue-search", "returns-queue", "reservations-staff"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302, name)

    def test_member_cannot_access_staff_pages(self):
        self.client.force_login(make_user())
        for name in ("issue-search", "returns-queue", "reservations-staff"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 403, name)

    def test_staff_sees_issue_search_and_returns_queue(self):
        self.client.force_login(make_staff_user())
        self.assertEqual(self.client.get(reverse("issue-search")).status_code, 200)
        self.assertEqual(self.client.get(reverse("returns-queue")).status_code, 200)


class IssueFlowViewTests(TestCase):
    def test_full_issue_flow_via_views(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        book = make_book(copies=1)
        member = make_member()

        # Step 2 page loads with the copy radio buttons
        response = self.client.get(reverse("issue-form", kwargs={"book_pk": book.pk}))
        self.assertContains(response, "Confirm issue")

        response = self.client.post(
            reverse("issue-form", kwargs={"book_pk": book.pk}),
            data={"copy": book.copies.first().pk, "card_number": member.card_number, "due_on": ""},
        )
        loan = Loan.objects.get(copy=book.copies.first())
        self.assertRedirects(response, reverse("loan-detail", kwargs={"pk": loan.pk}))

    def test_issue_via_view_rejects_unknown_card(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        book = make_book(copies=1)
        response = self.client.post(
            reverse("issue-form", kwargs={"book_pk": book.pk}),
            data={"copy": book.copies.first().pk, "card_number": "LIB-NOTEXISTX", "due_on": ""},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Loan.objects.exists())

    def test_member_cannot_issue(self):
        self.client.force_login(make_user())
        book = make_book(copies=1)
        member = make_member()
        response = self.client.post(
            reverse("issue-form", kwargs={"book_pk": book.pk}),
            data={"copy": book.copies.first().pk, "card_number": member.card_number, "due_on": ""},
        )
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Loan.objects.exists())


class ReturnFlowViewTests(TestCase):
    def test_return_via_view(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        loan = make_loan()
        response = self.client.post(
            reverse("loan-return", kwargs={"pk": loan.pk}), data={"note": ""}
        )
        loan.refresh_from_db()
        self.assertIsNotNone(loan.returned_at)
        self.assertEqual(response.status_code, 302)

    def test_return_is_post_only(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        loan = make_loan()
        response = self.client.get(reverse("loan-return", kwargs={"pk": loan.pk}))
        self.assertEqual(response.status_code, 405)
        loan.refresh_from_db()
        self.assertIsNone(loan.returned_at)

    def test_overdue_return_redirects_to_fine(self):
        """Regression: overdue returns previously crashed the view when a fine
        was assessed (reverse OneToOne has no ``fine_id`` attribute)."""

        staff = make_staff_user()
        self.client.force_login(staff)
        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        response = self.client.post(
            reverse("loan-return", kwargs={"pk": loan.pk}), data={"note": ""}, follow=True
        )
        from apps.finance.models import Fine

        fine = Fine.objects.get(loan=loan)
        self.assertRedirects(response, reverse("fine-detail", kwargs={"pk": fine.pk}))

    def test_duplicate_return_via_view_shows_error(self):
        staff = make_staff_user()
        self.client.force_login(staff)
        loan = make_loan()
        self.client.post(reverse("loan-return", kwargs={"pk": loan.pk}), data={"note": ""})
        response = self.client.post(
            reverse("loan-return", kwargs={"pk": loan.pk}), data={"note": ""}, follow=True
        )
        self.assertContains(response, "already been returned")


class ReservationViewTests(TestCase):
    def _book_with_no_available_copies(self):
        book = make_book(copies=1)
        member = make_member()
        make_loan(copy=book.copies.first(), member=member)
        return book

    def test_member_reserves_own_account(self):
        member = make_member()
        self.client.force_login(member.user)
        book = self._book_with_no_available_copies()
        response = self.client.post(reverse("reservation-create", kwargs={"book_pk": book.pk}))
        self.assertRedirects(response, reverse("my-reservations"))
        self.assertTrue(Reservation.objects.filter(book=book, member=member).exists())

    def test_member_cannot_reserve_for_someone_else(self):
        """There is no member parameter at all: reservation is always for the
        logged-in profile, so a URL/form can never target another member."""
        attacker = make_member()
        self.client.force_login(attacker.user)
        book = self._book_with_no_available_copies()
        victim = make_member()
        self.client.post(reverse("reservation-create", kwargs={"book_pk": book.pk}))
        self.assertFalse(Reservation.objects.filter(member=victim).exists())

    def test_anonymous_cannot_reserve(self):
        book = self._book_with_no_available_copies()
        response = self.client.post(reverse("reservation-create", kwargs={"book_pk": book.pk}))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Reservation.objects.exists())

    def test_member_cannot_cancel_foreign_reservation(self):
        from apps.circulation import services as _services

        book = make_book(copies=0)
        owner = make_member()
        reservation = _services.create_reservation(book_id=book.pk, member=owner)
        stranger = make_member()
        self.client.force_login(stranger.user)
        self.client.post(reverse("reservation-cancel", kwargs={"pk": reservation.pk}))
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.WAITING)


class ManagementCommandTests(TestCase):
    def test_expire_reservations_command(self):
        staff = make_staff_user()
        book = make_book(copies=1)
        loan = make_loan(copy=book.copies.first(), member=make_member())
        from apps.circulation import services as _services

        reservation = _services.create_reservation(book_id=book.pk, member=make_member())
        _services.return_book_copy(loan_id=loan.pk, staff_user=staff)
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.READY)

        # Age the pickup window into the past (the command runs at real "now").
        Reservation.objects.filter(pk=reservation.pk).update(
            ready_at=timezone.now() - timedelta(days=10),
            pickup_deadline=timezone.now() - timedelta(days=3),
        )

        out = StringIO()
        call_command("expire_reservations", stdout=out)
        self.assertIn("Expired 1", out.getvalue())
        reservation.refresh_from_db()
        self.assertEqual(reservation.status, ReservationStatus.EXPIRED)

    def test_assess_overdue_fines_command(self):
        from decimal import Decimal

        from apps.finance.models import Fine

        loan = make_loan()
        backdate_loan(loan, issued_days_ago=40, due_days_ago=10)
        out = StringIO()
        call_command("assess_overdue_fines", stdout=out)
        self.assertIn("Assessed 1", out.getvalue())
        fine = Fine.objects.get(loan=loan)
        policy = get_policy()
        self.assertEqual(
            fine.amount, Decimal(f"{(10 - policy.grace_days) * policy.fine_per_day:.2f}")
        )

        # Re-running is safe and does not double-charge.
        call_command("assess_overdue_fines", stdout=StringIO())
        self.assertEqual(Fine.objects.filter(loan=loan).count(), 1)
        self.assertEqual(Fine.objects.get(loan=loan).amount, fine.amount)
