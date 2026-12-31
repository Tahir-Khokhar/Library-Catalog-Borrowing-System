"""Member profiles and library-card identifiers.

Passwords are handled exclusively by ``django.contrib.auth`` -- this model
never stores credential material. Membership "expired" is *derived* from
``membership_expires_on`` so no scheduled job is required for correctness.
"""

from __future__ import annotations

import secrets

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

# Unambiguous alphabet: no I/O/0/1 look-alikes.
_CARD_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_CARD_BODY_LENGTH = 10


class MemberStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    SUSPENDED = "suspended", "Suspended"


class EffectiveStatus(models.TextChoices):
    ACTIVE = "active", "Active"
    SUSPENDED = "suspended", "Suspended"
    EXPIRED = "expired", "Expired"


class MemberProfile(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="member_profile"
    )
    card_number = models.CharField(max_length=16, unique=True, editable=False, db_index=True)
    status = models.CharField(
        max_length=16, choices=MemberStatus.choices, default=MemberStatus.ACTIVE, db_index=True
    )
    membership_expires_on = models.DateField(null=True, blank=True)
    phone = models.CharField(max_length=32, blank=True)
    address = models.TextField(blank=True)
    # Staff-only free-text notes (never shown to the member).
    staff_notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["user__username"]
        constraints = [
            models.CheckConstraint(
                check=Q(status__in=MemberStatus.values), name="members_status_valid"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user.get_username()} ({self.card_number})"

    # -- card numbers -------------------------------------------------------
    @staticmethod
    def generate_card_number() -> str:
        body = "".join(secrets.choice(_CARD_ALPHABET) for _ in range(_CARD_BODY_LENGTH))
        return f"LIB-{body}"

    def _assign_card_number(self) -> None:
        if self.card_number:
            return
        for _ in range(10):
            candidate = self.generate_card_number()
            if not MemberProfile.objects.filter(card_number=candidate).exists():
                self.card_number = candidate
                return
        # Practically unreachable (~31^10 space); the unique constraint is the
        # real guarantee and an IntegrityError here is acceptable.
        raise RuntimeError("Could not allocate a unique card number.")

    def save(self, *args, **kwargs):
        self._assign_card_number()
        self.full_clean(exclude=["card_number"])
        super().save(*args, **kwargs)

    # -- membership state ----------------------------------------------------
    @property
    def is_expired(self) -> bool:
        return (
            self.membership_expires_on is not None
            and self.membership_expires_on < timezone.localdate()
        )

    @property
    def effective_status(self) -> str:
        if self.status == MemberStatus.SUSPENDED:
            return EffectiveStatus.SUSPENDED
        if self.is_expired:
            return EffectiveStatus.EXPIRED
        return EffectiveStatus.ACTIVE

    @property
    def is_eligible(self) -> bool:
        """May borrow/reserve: active account, active membership, not expired."""
        return (
            self.status == MemberStatus.ACTIVE
            and not self.is_expired
            and self.user.is_active
        )

    @property
    def display_name(self) -> str:
        return self.user.get_full_name() or self.user.get_username()
