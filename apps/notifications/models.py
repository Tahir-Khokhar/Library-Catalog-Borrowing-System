"""Idempotency records for outbound notifications."""

from __future__ import annotations

from django.db import models

from apps.circulation.models import Loan


class NotificationKind(models.TextChoices):
    DUE_NOTICE = "due_notice", "Due-date notice on issue"


class NotificationLog(models.Model):
    """One row per (loan, kind) notification actually handed to the backend.

    The unique constraint is what makes delivery idempotent: a retried or
    double-fired signal finds an existing row and skips sending.
    """

    loan = models.ForeignKey(Loan, on_delete=models.CASCADE, related_name="notification_logs")
    kind = models.CharField(
        max_length=32, choices=NotificationKind.choices, default=NotificationKind.DUE_NOTICE
    )
    sent_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-sent_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["loan", "kind"], name="notifications_unique_per_loan_kind"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} for loan #{self.loan_id}"
