"""Member view tests: registration flow, self-service pages, staff pages,
cross-member access denial (IDOR)."""

from django.test import TestCase
from django.urls import reverse

from apps.members.models import MemberProfile
from tests.helpers import make_member, make_staff_user, make_user


class RegistrationViewTests(TestCase):
    def test_registration_creates_and_logs_in(self):
        data = {
            "username": "fresh-member",
            "email": "fresh@example.org",
            "first_name": "Fresh",
            "last_name": "Member",
            "password1": "very-secure-passphrase-42",
            "password2": "very-secure-passphrase-42",
            "phone": "555-0100",
            "address": "1 Library Lane",
        }
        response = self.client.post(reverse("member-register"), data)
        self.assertRedirects(response, reverse("my-card"))
        profile = MemberProfile.objects.get(user__username="fresh-member")
        self.assertTrue(profile.card_number.startswith("LIB-"))

    def test_weak_password_rejected(self):
        response = self.client.post(
            reverse("member-register"),
            data={
                "username": "weakpw", "email": "weak@example.org",
                "password1": "password", "password2": "password",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(MemberProfile.objects.filter(user__username="weakpw").exists())

    def test_duplicate_email_rejected(self):
        make_user(email="taken@example.org")
        response = self.client.post(
            reverse("member-register"),
            data={
                "username": "another", "email": "taken@example.org",
                "password1": "very-secure-passphrase-42", "password2": "very-secure-passphrase-42",
            },
        )
        self.assertContains(response, "already registered")

    def test_authenticated_user_redirected_away(self):
        profile = make_member()
        self.client.force_login(profile.user)
        response = self.client.get(reverse("member-register"))
        self.assertRedirects(response, reverse("my-profile"))


class SelfServiceAccessTests(TestCase):
    def test_anonymous_redirected_to_login(self):
        for name in ("my-profile", "my-card", "my-loans", "my-reservations", "my-fines"):
            response = self.client.get(reverse(name))
            self.assertEqual(response.status_code, 302, name)

    def test_member_sees_own_data(self):
        profile = make_member()
        self.client.force_login(profile.user)
        response = self.client.get(reverse("my-card"))
        self.assertContains(response, profile.card_number)

    def test_staff_pages_deny_plain_members(self):
        member_user = make_user()
        target = make_member()
        self.client.force_login(member_user)
        response = self.client.get(reverse("member-detail", kwargs={"pk": target.pk}))
        self.assertEqual(response.status_code, 403)

    def test_staff_can_manage_members(self):
        staff = make_staff_user()
        target = make_member()
        self.client.force_login(staff)
        response = self.client.get(reverse("member-detail", kwargs={"pk": target.pk}))
        self.assertContains(response, target.card_number)
        response = self.client.post(
            reverse("member-action", kwargs={"pk": target.pk, "action": "suspend"})
        )
        self.assertRedirects(response, reverse("member-detail", kwargs={"pk": target.pk}))
        target.refresh_from_db()
        self.assertEqual(target.status, "suspended")

    def test_suspend_action_is_post_only(self):
        staff = make_staff_user()
        target = make_member()
        self.client.force_login(staff)
        response = self.client.get(
            reverse("member-action", kwargs={"pk": target.pk, "action": "suspend"})
        )
        self.assertEqual(response.status_code, 405)
        self.assertEqual(MemberProfile.objects.get(pk=target.pk).status, "active")

    def test_profile_edit_does_not_expose_status(self):
        profile = make_member()
        self.client.force_login(profile.user)
        response = self.client.get(reverse("my-profile"))
        self.assertNotContains(response, 'name="status"')
        # Self-service form cannot mutate membership state via forged POST.
        response = self.client.post(
            reverse("my-profile"),
            data={"phone": "1", "address": "2", "status": "suspended"},
        )
        profile.refresh_from_db()
        self.assertEqual(profile.status, "active")
