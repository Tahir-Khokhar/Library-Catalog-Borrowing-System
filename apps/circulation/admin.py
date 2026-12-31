from django.contrib import admin

from apps.circulation.models import Loan, Reservation


@admin.register(Loan)
class LoanAdmin(admin.ModelAdmin):
    list_display = [
        "id", "book_title", "copy_barcode", "member_card", "issued_at",
        "due_on", "returned_at", "is_overdue_display",
    ]
    list_filter = ["returned_at"]
    search_fields = [
        "copy__barcode", "copy__book__title", "member__card_number", "member__user__username",
    ]
    readonly_fields = ["created_at", "updated_at"]

    @admin.display(description="Book")
    def book_title(self, obj):
        return obj.copy.book.title

    @admin.display(description="Barcode")
    def copy_barcode(self, obj):
        return obj.copy.barcode

    @admin.display(description="Member")
    def member_card(self, obj):
        return obj.member.card_number

    @admin.display(description="Overdue?", boolean=True)
    def is_overdue_display(self, obj):
        return obj.is_overdue

    actions = ["return_selected"]

    @admin.action(description="Return selected loans")
    def return_selected(self, request, queryset):
        from apps.circulation import services
        from core.exceptions import ServiceError

        count = 0
        for loan in queryset.filter(returned_at__isnull=True):
            try:
                services.return_book_copy(loan_id=loan.pk, staff_user=request.user)
            except ServiceError as exc:
                self.message_user(request, f"Loan #{loan.pk}: {exc}", level="ERROR")
            else:
                count += 1
        self.message_user(request, f"{count} loan(s) returned.")


@admin.register(Reservation)
class ReservationAdmin(admin.ModelAdmin):
    list_display = [
        "id", "book_title", "member_card", "status", "queue_position",
        "created_at", "pickup_deadline",
    ]
    list_filter = ["status"]
    search_fields = ["book__title", "member__card_number", "member__user__username"]
    readonly_fields = ["created_at", "updated_at"]

    @admin.display(description="Book")
    def book_title(self, obj):
        return obj.book.title

    @admin.display(description="Member")
    def member_card(self, obj):
        return obj.member.card_number
