"""Finance admin.

Ledger integrity in the admin too: Payment rows are fully read-only (they are
append-only audit records; corrections happen via the reversal service), and
the Fine admin offers a guarded void action but no delete.
"""

from django.contrib import admin, messages

from apps.finance.models import Fine, LibraryPolicy, Payment


@admin.register(LibraryPolicy)
class LibraryPolicyAdmin(admin.ModelAdmin):
    list_display = [
        "name",
        "is_active",
        "loan_days",
        "grace_days",
        "fine_per_day",
        "currency",
        "max_active_loans",
        "reservation_hold_days",
    ]
    list_editable = [
        "loan_days",
        "grace_days",
        "fine_per_day",
        "currency",
        "max_active_loans",
        "reservation_hold_days",
    ]

    def save_model(self, request, obj, form, change):
        """Activating one policy deactivates others (single-active invariant)."""
        if obj.is_active:
            LibraryPolicy.objects.exclude(pk=obj.pk).update(is_active=False)
        super().save_model(request, obj, form, change)


@admin.register(Fine)
class FineAdmin(admin.ModelAdmin):
    list_display = ["id", "loan", "member", "amount", "status", "assessed_at"]
    list_filter = ["status"]
    search_fields = [
        "loan__member__card_number",
        "loan__member__user__username",
        "loan__copy__book__title",
    ]
    readonly_fields = ["created_at", "updated_at"]

    def get_actions(self, request):
        actions = super().get_actions(request)
        # No delete action for fines: financial records are not deletable.
        if "delete_selected" in actions:
            del actions["delete_selected"]
        return actions

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Member")
    def member(self, obj):
        return obj.loan.member.card_number

    actions = ["void_selected"]

    @admin.action(description="Void selected fines (no payments allowed)")
    def void_selected(self, request, queryset):
        from apps.finance import services
        from core.exceptions import ServiceError

        count = 0
        for fine in queryset:
            try:
                services.void_fine(fine=fine, reason="Voided via admin", staff_user=request.user)
            except ServiceError as exc:
                messages.error(request, f"Fine #{fine.pk}: {exc}")
            else:
                count += 1
        messages.success(request, f"{count} fine(s) voided.")


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    """Read-only ledger view. No add/change/delete, ever."""

    list_display = [
        "id",
        "fine",
        "amount",
        "method",
        "is_reversal",
        "reverses",
        "recorded_by",
        "created_at",
    ]
    list_filter = ["method", "is_reversal"]
    search_fields = ["reference", "fine__loan__member__card_number"]
    readonly_fields = [f.name for f in Payment._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
