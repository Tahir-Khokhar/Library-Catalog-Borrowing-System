"""Append-only audit trail for important library operations.

One row per recorded event: who did it (actor), what happened (action slug),
on which object, when, and a small sanitised JSON detail. Rows are created
only through :func:`apps.audit.services.record_audit`; the model exposes no
add/change/delete permissions and Django Admin is strictly read-only, so the
trail cannot be quietly rewritten.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models


class AuditLog(models.Model):
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="audit_logs",
        help_text="User responsible for the event; NULL for system processes.",
    )
    # Dotted slug, e.g. "circulation.loan.issued" (see services.py for the
    # registry). CharField rather than choices so new events need no migration.
    action = models.CharField(max_length=64, db_index=True)
    object_type = models.CharField(max_length=64, db_index=True, blank=True)
    object_id = models.CharField(max_length=64, blank=True)
    object_repr = models.CharField(max_length=200, blank=True)
    # Small, sanitised: field names/counts/ids only -- never secrets, never
    # personal data beyond what object_repr already shows.
    detail = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["object_type", "object_id"]),
            models.Index(fields=["action", "created_at"]),
        ]
        # Append-only: only the view permission exists at all.
        default_permissions = ("view",)

    def __str__(self) -> str:
        actor = self.actor.get_username() if self.actor_id else "system"
        target = f"{self.object_type}#{self.object_id}" if self.object_type else "-"
        return f"{self.created_at:%Y-%m-%d %H:%M} {actor} {self.action} {target}"
