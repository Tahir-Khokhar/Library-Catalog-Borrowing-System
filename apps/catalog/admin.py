"""Django admin configuration: efficient lists, filters, guarded actions."""

from django.contrib import admin

from apps.catalog.models import Author, Book, BookCopy, Category, CopyStatus, Publisher


class BookCopyInline(admin.TabularInline):
    model = BookCopy
    extra = 0
    fields = ["copy_number", "barcode", "condition", "status", "notes"]
    readonly_fields = ["barcode"]
    show_change_link = True


@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):
    list_display = ["name", "book_count"]
    search_fields = ["name"]

    @admin.display(description="Books")
    def book_count(self, obj):
        return obj.books.count()


@admin.register(Publisher)
class PublisherAdmin(admin.ModelAdmin):
    list_display = ["name"]
    search_fields = ["name"]


@admin.register(Category)
class CategoryAdmin(admin.ModelAdmin):
    list_display = ["name"]
    search_fields = ["name"]


@admin.register(Book)
class BookAdmin(admin.ModelAdmin):
    list_display = [
        "title", "display_authors", "isbn_13", "publication_year",
        "total_copies", "borrow_count", "is_archived",
    ]
    search_fields = ["title", "isbn_10", "isbn_13", "authors__name"]
    list_filter = ["is_archived", "categories", "publication_year"]
    inlines = [BookCopyInline]
    readonly_fields = ["borrow_count", "created_at", "updated_at"]
    autocomplete_fields = ["authors", "categories"]

    @admin.display(description="Authors")
    def display_authors(self, obj):
        return ", ".join(a.name for a in obj.authors.all()[:3]) or "—"

    @admin.display(description="Copies")
    def total_copies(self, obj):
        return obj.copies.count()


@admin.register(BookCopy)
class BookCopyAdmin(admin.ModelAdmin):
    list_display = ["barcode", "book_title", "copy_number", "condition", "status", "updated_at"]
    list_filter = ["status", "condition"]
    search_fields = ["barcode", "book__title", "book__isbn_13"]
    readonly_fields = ["barcode", "created_at", "updated_at"]

    @admin.display(description="Book", ordering="book__title")
    def book_title(self, obj):
        return obj.book.title

    actions = ["mark_lost", "mark_maintenance"]

    @admin.action(description="Mark selected copies as lost")
    def mark_lost(self, request, queryset):
        from apps.catalog import services
        from core.exceptions import ServiceError

        updated = 0
        for copy in queryset:
            try:
                services.set_copy_status(copy, CopyStatus.LOST)
            except ServiceError:
                self.message_user(request, f"Copy {copy.barcode}: cannot mark lost.", level="ERROR")
            else:
                updated += 1
        self.message_user(request, f"{updated} copy/copies marked lost.")

    @admin.action(description="Mark selected copies as under maintenance")
    def mark_maintenance(self, request, queryset):
        from apps.catalog import services
        from core.exceptions import ServiceError

        updated = 0
        for copy in queryset:
            try:
                services.set_copy_status(copy, CopyStatus.MAINTENANCE)
            except ServiceError:
                self.message_user(request, f"Copy {copy.barcode}: cannot set maintenance.", level="ERROR")
            else:
                updated += 1
        self.message_user(request, f"{updated} copy/copies set to maintenance.")
