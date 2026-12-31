from django.contrib import admin

from apps.imports.models import ImportBatch


@admin.register(ImportBatch)
class ImportBatchAdmin(admin.ModelAdmin):
    list_display = ["filename", "mode", "status", "created_by", "created_at"]
    list_filter = ["status", "mode"]
    search_fields = ["filename"]
    readonly_fields = [
        "filename", "file_size", "mode", "status", "raw_text", "summary",
        "error_message", "created_by", "created_at", "updated_at",
    ]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
