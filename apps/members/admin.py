from django.contrib import admin

from apps.members.models import MemberProfile


@admin.register(MemberProfile)
class MemberProfileAdmin(admin.ModelAdmin):
    list_display = [
        "card_number", "username", "full_name", "email", "status",
        "membership_expires_on", "effective_status",
    ]
    search_fields = ["card_number", "user__username", "user__email", "user__first_name", "user__last_name"]
    list_filter = ["status"]
    readonly_fields = ["card_number", "created_at", "updated_at"]

    @admin.display(description="Username", ordering="user__username")
    def username(self, obj):
        return obj.user.username

    @admin.display(description="Name")
    def full_name(self, obj):
        return obj.user.get_full_name() or "—"

    @admin.display(description="Email", ordering="user__email")
    def email(self, obj):
        return obj.user.email or "—"
