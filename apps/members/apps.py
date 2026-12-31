from django.apps import AppConfig


class MembersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.members"
    verbose_name = "Members"

    def ready(self):
        from django.db.models.signals import post_migrate

        from apps.members.group_signals import ensure_librarians_group

        post_migrate.connect(
            ensure_librarians_group, dispatch_uid="members_ensure_librarians_group"
        )
