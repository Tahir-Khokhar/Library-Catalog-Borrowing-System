"""Assess overdue fines for all active overdue loans (cron-friendly).

``python manage.py assess_overdue_fines`` -- uses the active LibraryPolicy
(grace period, daily rate). Safe to re-run; loans already carrying a fine are
re-assessed only when that increases the amount and no payments exist.
"""

from django.core.management.base import BaseCommand

from apps.finance import services


class Command(BaseCommand):
    help = "Create/update fines for every active overdue loan, per the active library policy."

    def handle(self, *args, **options):
        fines = services.assess_overdue_fines()
        self.stdout.write(self.style.SUCCESS(f"Assessed {len(fines)} fine(s)."))
