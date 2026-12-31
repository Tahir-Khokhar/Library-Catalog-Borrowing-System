"""Catalog admin: books (with CSV import/export) and authors."""

from django.contrib import admin
from django.db.models import Count
from import_export.admin import ImportExportModelAdmin

from .models import Author, Book
from .resources import BookResource


@admin.register(Author)
class AuthorAdmin(admin.ModelAdmin):
    list_display = ("name", "book_count")
    search_fields = ("name",)

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(_book_count=Count("books"))

    def book_count(self, obj):
        return obj._book_count

    book_count.short_description = "Books"


@admin.register(Book)
class BookAdmin(ImportExportModelAdmin):
    """Bulk CSV import/export lives here (see catalog.resources.BookResource):

    use the Import/Export buttons at the top right. Invalid ISBNs, bad
    checksums and duplicate shelf entries are reported per row, and a
    repeated ISBN grows the shelf instead of duplicating the book.
    """

    resource_classes = [BookResource]
    list_display = (
        "title",
        "isbn",
        "author_names",
        "total_copies",
        "available_copies",
        "times_borrowed",
    )
    search_fields = ("title", "isbn", "authors__name")
    list_filter = ("publication_year",)

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        # Let staff paste hyphenated ISBNs; the model normalises on save
        # and clean() runs before uniqueness checks, so duplicates are
        # caught as form errors, not IntegrityError 500s.
        if db_field.name == "isbn":
            kwargs["max_length"] = 30
        return super().formfield_for_dbfield(db_field, request, **kwargs)

    def get_queryset(self, request):
        # prefetch_related, or the author column becomes one query per row.
        return super().get_queryset(request).prefetch_related("authors")
