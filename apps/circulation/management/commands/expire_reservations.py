"""Expire reservations past their pickup window (cron-friendly).

Makes hold-period expiry testable and schedulable: run via cron/CI as
``python manage.py expire_reservations``. Idempotent.
"""

from django.core.management.base import BaseCommand

from apps.circulation import services


class Command(BaseCommand):
    help = "Expire 'ready for pickup' reservations whose deadline has passed and re-allocate held copies."

    def handle(self, *args, **options):
        expired = services.expire_ready_reservations()
        self.stdout.write(self.style.SUCCESS(f"Expired {len(expired)} reservation(s)."))
