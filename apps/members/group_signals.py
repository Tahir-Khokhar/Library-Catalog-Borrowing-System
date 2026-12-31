"""Ensure the 'Librarians' group exists with the operational permissions.

Runs on every ``post_migrate`` (idempotent): it (re)assigns the full set of
staff permissions to the Librarians group. Permission rows are created by
Django's post-migrate signal rather than migrations, so a per-run sync is the
reliable way to keep the group correct on both fresh and existing databases.
"""

from __future__ import annotations

from django.db.models import Q

GROUP_NAME = "Librarians"

# (app_label, [model names]) whose full permission sets staff need.
PERMITTED_MODELS = [
    ("catalog", ["book", "bookcopy", "author", "publisher", "category"]),
    ("circulation", ["loan", "reservation"]),
    ("finance", ["fine", "payment", "librarypolicy"]),
    ("imports", ["importbatch"]),
    ("members", ["memberprofile"]),
    ("notifications", ["notificationlog"]),
]


def _permission_filter():
    query = Q()
    for app_label, models in PERMITTED_MODELS:
        query |= Q(content_type__app_label=app_label, content_type__model__in=models)
    return query


def ensure_librarians_group(**kwargs):
    from django.contrib.auth.models import Group, Permission

    group, _created = Group.objects.get_or_create(name=GROUP_NAME)
    permissions = Permission.objects.filter(_permission_filter())
    group.permissions.set(permissions)
