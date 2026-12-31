"""Staff member-management view tests (create, edit, extend, filters)."""

from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.members.models import MemberProfile
from tests.helpers import make_member, make_staff_user, make_user


class MemberStaffEditTests(TestCase):
    def setUp(self):
        self.staff = make_staff_user()
        self.client.force_login(self.staff)
        self.member = make_member()

    def test_member_list_search_and_filters(self):
        response = self.client.get(reverse("member-list"), data={"q": self.member.card_number})
        self.assertContains(response, self.member.card_number)
        response = self.client.get(reverse("member-list"), data={"status": "active"})
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("member-list"), data={"status": "suspended"})
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("member-list"), data={"status": "expired"})
        self.assertEqual(response.status_code, 200)

    def test_member_create_via_desk(self):
        data = {
            "username": "desk-member",
            "email": "desk@example.org",
            "first_name": "Desk",
            "last_name": "Member",
            "password1": "desk-secure-passphrase-1",
            "password2": "desk-secure-passphrase-1",
            "phone": "",
            "address": "",
        }
        response = self.client.post(reverse("member-add"), data)
        profile = MemberProfile.objects.get(user__username="desk-member")
        self.assertRedirects(response, reverse("member-detail", kwargs={"pk": profile.pk}))

    def test_member_edit_updates_expiry_and_contact(self):
        future = timezone.localdate() + timedelta(days=90)
        response = self.client.post(
            reverse("member-edit", kwargs={"pk": self.member.pk}),
            data={
                "status": "active",
                "membership_expires_on": future.isoformat(),
                "phone": "555-0111",
                "address": "Updated address",
                "staff_notes": "VIP reader",
            },
            follow=True,
        )
        self.member.refresh_from_db()
        self.assertEqual(self.member.membership_expires_on, future)
        self.assertEqual(self.member.phone, "555-0111")

    def test_member_extend_via_view(self):
        response = self.client.post(
            reverse("member-extend", kwargs={"pk": self.member.pk}),
            data={"years": "2"},
            follow=True,
        )
        self.member.refresh_from_db()
        # Extends from the existing (+365-day) expiry, not from today.
        self.assertEqual(
            self.member.membership_expires_on,
            timezone.localdate() + timedelta(days=365 + 730),
        )

    def test_reactivate_via_action(self):
        from apps.members import services

        services.suspend_member(self.member)
        response = self.client.post(
            reverse("member-action", kwargs={"pk": self.member.pk, "action": "reactivate"}),
            follow=True,
        )
        self.member.refresh_from_db()
        self.assertEqual(self.member.status, "active")

    def test_unknown_action_rejected(self):
        response = self.client.post(
            reverse("member-action", kwargs={"pk": self.member.pk, "action": "explode"}),
            follow=True,
        )
        self.assertContains(response, "Unknown action")
        self.member.refresh_from_db()
        self.assertEqual(self.member.status, "active")
