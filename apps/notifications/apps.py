from django.apps import AppConfig


class NotificationsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.notifications"
    verbose_name = "Notifications"

    def ready(self):
        # Thin post_save hook: Loan creation schedules the due-date notice via
        # transaction.on_commit. All logic lives in the notification service.
        from apps.notifications import signals  # noqa: F401
