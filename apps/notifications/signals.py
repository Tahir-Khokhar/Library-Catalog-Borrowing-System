"""Thin signal wiring: Loan creation -> due-date notice after commit.

The receiver does no work beyond scheduling; all logic and error handling
live in the notification service. ``dispatch_uid`` guards against accidental
double registration.
"""

from __future__ import annotations

from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.circulation.models import Loan
from apps.notifications.services import send_due_date_notice


@receiver(post_save, sender=Loan, dispatch_uid="notifications_loan_due_notice")
def schedule_due_date_notice(sender, instance, created, raw=False, **kwargs):
    """Schedule the due-date notice once the creating transaction commits."""
    if raw or not created:
        return
    transaction.on_commit(lambda: send_due_date_notice(instance.pk))
