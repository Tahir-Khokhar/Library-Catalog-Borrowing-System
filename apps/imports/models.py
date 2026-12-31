"""Bookkeeping for CSV bulk imports (preview → commit workflow)."""

from __future__ import annotations

from django.conf import settings
from django.db import models


class ImportBatch(models.Model):
    """One CSV upload. The raw text is retained so the commit stage can be run
    from the exact content that was previewed (no session fragility)."""

    class Mode(models.TextChoices):
        PREVIEW = "preview", "Preview (dry run)"
        COMMIT = "commit", "Commit"

    class Status(models.TextChoices):
        PREVIEWED = "previewed", "Previewed"
        COMMITTED = "committed", "Committed"
        FAILED = "failed", "Failed"

    filename = models.CharField(max_length=255)
    file_size = models.PositiveIntegerField(default=0)
    mode = models.CharField(max_length=16, choices=Mode.choices, default=Mode.PREVIEW)
    status = models.CharField(
        max_length=16, choices=Status.choices, default=Status.PREVIEWED, db_index=True
    )
    raw_text = models.TextField(blank=True)
    summary = models.JSONField(default=dict, blank=True)
    error_message = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="import_batches",
    )

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Import {self.filename} ({self.status})"
