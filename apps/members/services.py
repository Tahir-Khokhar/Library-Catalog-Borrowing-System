"""Member lifecycle services: registration and status management."""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.members.models import EffectiveStatus, MemberProfile, MemberStatus
from core.exceptions import ServiceError

# SAMPLE membership term: self-registered and desk-registered members get one
# year; staff can change the expiry per member at any time.
DEFAULT_MEMBERSHIP_YEARS = 1


@transaction.atomic
def register_member(
    *, username: str, email: str, password: str, first_name: str = "", last_name: str = "",
    phone: str = "", address: str = "", expires_on=None,
) -> MemberProfile:
    """Create an authenticated user plus an active member profile."""
    if MemberProfile.objects.filter(user__username=username).exists():
        raise ServiceError("That username is already registered.", code="duplicate")

    from django.contrib.auth import get_user_model

    user_model = get_user_model()
    user = user_model.objects.create_user(
        username=username,
        email=email,
        password=password,
        first_name=first_name[:150],
        last_name=last_name[:150],
    )
    if expires_on is None:
        expires_on = timezone.localdate() + timedelta(days=365 * DEFAULT_MEMBERSHIP_YEARS)
    profile = MemberProfile(
        user=user, status=MemberStatus.ACTIVE, membership_expires_on=expires_on,
        phone=phone[:32], address=address,
    )
    profile.save()
    return profile


@transaction.atomic
def suspend_member(profile: MemberProfile, *, reason: str = "") -> MemberProfile:
    profile.status = MemberStatus.SUSPENDED
    profile.save(update_fields=["status", "updated_at"])
    return profile


@transaction.atomic
def reactivate_member(profile: MemberProfile) -> MemberProfile:
    """Clear suspension. An expired membership stays expired until renewed."""
    profile.status = MemberStatus.ACTIVE
    profile.save(update_fields=["status", "updated_at"])
    return profile


@transaction.atomic
def extend_membership(profile: MemberProfile, *, years: int = 1) -> MemberProfile:
    """Extend membership by ``years`` from max(today, current expiry)."""
    if years < 1 or years > 5:
        raise ServiceError("Membership can be extended by 1 to 5 years.", code="range")
    base = profile.membership_expires_on or timezone.localdate()
    if base < timezone.localdate():
        base = timezone.localdate()
    profile.membership_expires_on = base + timedelta(days=365 * years)
    profile.save(update_fields=["membership_expires_on", "updated_at"])
    return profile


def profile_for_user(user) -> MemberProfile | None:
    if not user.is_authenticated:
        return None
    return MemberProfile.objects.filter(user=user).first()


__all__ = [
    "register_member",
    "suspend_member",
    "reactivate_member",
    "extend_membership",
    "profile_for_user",
    "DEFAULT_MEMBERSHIP_YEARS",
    "EffectiveStatus",
]
