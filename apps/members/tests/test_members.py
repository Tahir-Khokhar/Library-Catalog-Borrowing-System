"""Member profile, card numbers, membership states, and lifecycle services."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.members import services
from apps.members.models import EffectiveStatus, MemberProfile, MemberStatus
from core.exceptions import ServiceError
from tests.helpers import make_member


class CardNumberTests(TestCase):
    def test_card_generated_unique_format(self):
        a = make_member()
        b = make_member()
        self.assertTrue(a.card_number.startswith("LIB-"))
        self.assertEqual(len(a.card_number), 14)  # LIB- + 10 chars
        self.assertNotEqual(a.card_number, b.card_number)

    def test_card_alphabet_is_unambiguous(self):
        profile = make_member()
        body = profile.card_number.split("-")[1]
        forbidden = set("IO01")
        self.assertFalse(forbidden & set(body))


class MembershipStateTests(TestCase):
    def test_active_member(self):
        member = make_member()
        self.assertEqual(member.effective_status, EffectiveStatus.ACTIVE)
        self.assertTrue(member.is_eligible)

    def test_suspended_member(self):
        member = make_member(status=MemberStatus.SUSPENDED)
        self.assertEqual(member.effective_status, EffectiveStatus.SUSPENDED)
        self.assertFalse(member.is_eligible)

    def test_expired_membership_derived_from_date(self):
        member = make_member(expires_on=timezone.localdate() - timedelta(days=1))
        self.assertEqual(member.effective_status, EffectiveStatus.EXPIRED)
        self.assertFalse(member.is_eligible)

    def test_expiry_today_is_still_active(self):
        member = make_member(expires_on=timezone.localdate())
        self.assertEqual(member.effective_status, EffectiveStatus.ACTIVE)

    def test_suspended_beats_expired(self):
        member = make_member(
            status=MemberStatus.SUSPENDED,
            expires_on=timezone.localdate() - timedelta(days=10),
        )
        self.assertEqual(member.effective_status, EffectiveStatus.SUSPENDED)


class RegistrationServiceTests(TestCase):
    def test_register_member_creates_user_and_profile(self):
        profile = services.register_member(
            username="newmember",
            email="new@example.org",
            password="strong-pass-123",
            first_name="New",
            last_name="Member",
        )
        self.assertEqual(profile.user.username, "newmember")
        self.assertTrue(profile.user.check_password("strong-pass-123"))
        self.assertEqual(profile.effective_status, EffectiveStatus.ACTIVE)
        # Default membership term is one year.
        self.assertEqual(profile.membership_expires_on, timezone.localdate() + timedelta(days=365))

    def test_duplicate_username_rejected(self):
        services.register_member(username="dup", email="a@example.org", password="strong-pass-123")
        with self.assertRaises(ServiceError):
            services.register_member(
                username="dup", email="b@example.org", password="strong-pass-123"
            )

    def test_password_not_stored_in_plaintext(self):
        profile = services.register_member(
            username="hashme", email="h@example.org", password="strong-pass-123"
        )
        serialized = str(profile.user.password)
        self.assertNotIn("strong-pass-123", serialized)
        self.assertTrue(serialized.startswith("pbkdf2_"))


class LifecycleServiceTests(TestCase):
    def test_suspend_and_reactivate(self):
        member = make_member()
        services.suspend_member(member, reason="policy violation")
        self.assertEqual(MemberProfile.objects.get(pk=member.pk).status, MemberStatus.SUSPENDED)
        services.reactivate_member(member)
        self.assertEqual(MemberProfile.objects.get(pk=member.pk).status, MemberStatus.ACTIVE)

    def test_reactivate_does_not_fix_expired_date(self):
        member = make_member(expires_on=timezone.localdate() - timedelta(days=30))
        services.reactivate_member(member)
        member.refresh_from_db()
        self.assertEqual(member.effective_status, EffectiveStatus.EXPIRED)

    def test_extend_membership_from_today(self):
        member = make_member(expires_on=timezone.localdate() - timedelta(days=100))
        services.extend_membership(member, years=1)
        self.assertEqual(member.membership_expires_on, timezone.localdate() + timedelta(days=365))

    def test_extend_membership_from_future_expiry(self):
        future = timezone.localdate() + timedelta(days=100)
        member = make_member(expires_on=future)
        services.extend_membership(member, years=2)
        self.assertEqual(member.membership_expires_on, future + timedelta(days=730))

    def test_extend_bounds_enforced(self):
        member = make_member()
        with self.assertRaises(ServiceError):
            services.extend_membership(member, years=0)
        with self.assertRaises(ServiceError):
            services.extend_membership(member, years=6)
