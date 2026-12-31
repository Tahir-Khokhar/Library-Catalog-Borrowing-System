"""Seed the default LibraryPolicy row.

The values below are SAMPLE VALUES for development only. They are not a real
policy: production libraries must review and edit them via the admin
(Finance → Library policy) before go-live. The service layer self-heals a
missing row anyway; this migration just makes the first boot predictable.
"""

from django.db import migrations
from decimal import Decimal


def seed_default_policy(apps, schema_editor):
    LibraryPolicy = apps.get_model("finance", "LibraryPolicy")
    if not LibraryPolicy.objects.filter(is_active=True).exists():
        LibraryPolicy.objects.create(
            name="Default policy (SAMPLE VALUES)",
            is_active=True,
            loan_days=21,
            grace_days=3,
            fine_per_day=Decimal("0.50"),
            currency="USD",
            max_active_loans=5,
            reservation_hold_days=7,
        )


def unseed_default_policy(apps, schema_editor):
    LibraryPolicy = apps.get_model("finance", "LibraryPolicy")
    LibraryPolicy.objects.filter(name="Default policy (SAMPLE VALUES)").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("finance", "0001_initial"),
    ]

    operations = [
        migrations.RunPython(seed_default_policy, unseed_default_policy),
    ]
