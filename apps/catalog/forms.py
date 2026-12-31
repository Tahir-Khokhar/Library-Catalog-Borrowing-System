"""Catalog forms. ISBN normalisation/checksum happens here and again in the
service layer (defence in depth) -- never trust a single boundary."""

from __future__ import annotations

from django import forms
from django.core.exceptions import ValidationError

from apps.catalog import isbn as isbn_utils
from apps.catalog.isbn import ISBNError
from apps.catalog.models import Book, CopyCondition, CopyStatus


class BookForm(forms.ModelForm):
    authors = forms.CharField(
        required=False,
        max_length=600,
        help_text="Semicolon-separated author names, e.g. “Terry Pratchett; Stephen Baxter”.",
    )
    publisher_name = forms.CharField(required=False, max_length=200, label="Publisher")
    categories = forms.CharField(
        required=False, max_length=400, help_text="Semicolon-separated categories."
    )
    initial_copies = forms.IntegerField(
        required=False,
        min_value=0,
        max_value=50,
        initial=0,
        label="Physical copies to add",
        help_text="Number of physical copies to register with this book (0-50).",
    )

    class Meta:
        model = Book
        fields = [
            "title",
            "subtitle",
            "isbn_10",
            "isbn_13",
            "publication_year",
            "summary",
            "cover_url",
        ]
        widgets = {
            "summary": forms.Textarea(attrs={"rows": 4}),
        }
        labels = {"isbn_10": "ISBN-10", "isbn_13": "ISBN-13"}

    def clean_title(self) -> str:
        title = (self.cleaned_data.get("title") or "").strip()
        if not title:
            raise ValidationError("Title is required.")
        return title[:200]

    def clean_isbn_10(self) -> str:
        return self._clean_isbn("isbn_10", isbn_utils.is_valid_isbn10, "Invalid ISBN-10")

    def clean_isbn_13(self) -> str:
        return self._clean_isbn("isbn_13", isbn_utils.is_valid_isbn13, "Invalid ISBN-13")

    def _clean_isbn(self, field: str, checker, message: str) -> str:
        value = isbn_utils.normalize(self.cleaned_data.get(field) or "")
        if value and not checker(value):
            raise ValidationError(f"{message} (checksum failed).")
        return value

    def clean(self):
        cleaned = super().clean()
        isbn_10 = cleaned.get("isbn_10") or ""
        isbn_13 = cleaned.get("isbn_13") or ""
        if isbn_10 and isbn_13:
            try:
                pair = isbn_utils.parse(isbn_10)
            except ISBNError:
                raise ValidationError({"isbn_10": "Invalid ISBN-10."})
            if pair["isbn13"] != isbn_13:
                raise ValidationError(
                    "The ISBN-10 and ISBN-13 supplied refer to different ISBNs."
                )
        return cleaned


class BookLookupForm(forms.Form):
    """Staff ISBN metadata lookup against Open Library (explicit action only)."""

    isbn = forms.CharField(max_length=20, label="ISBN (10 or 13)")

    def clean_isbn(self) -> str:
        value = isbn_utils.normalize(self.cleaned_data.get("isbn") or "")
        if not value:
            raise ValidationError("Enter an ISBN.")
        try:
            isbn_utils.parse(value)
        except ISBNError as exc:
            raise ValidationError(str(exc))
        return value


class BookCopyForm(forms.Form):
    condition = forms.ChoiceField(choices=CopyCondition.choices, initial=CopyCondition.GOOD)
    notes = forms.CharField(required=False, max_length=500, widget=forms.Textarea(attrs={"rows": 2}))


class CopyStatusForm(forms.Form):
    """Staff-managed copy states only; circulation states are service-managed."""

    status = forms.ChoiceField(
        choices=[
            (CopyStatus.LOST, CopyStatus.LOST.label),
            (CopyStatus.MAINTENANCE, CopyStatus.MAINTENANCE.label),
            (CopyStatus.WITHDRAWN, CopyStatus.WITHDRAWN.label),
        ]
    )
