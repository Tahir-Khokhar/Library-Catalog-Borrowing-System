"""CSV upload form. Content validation happens in the import service; this
form only checks obvious properties (extension, size) for fast feedback."""

from __future__ import annotations

from django import forms
from django.conf import settings

CSV_HELP = (
    "Header row required: title,isbn,author,publisher,category,publication_year,copies. "
    "ISBN column optional; authors/categories semicolon-separated. UTF-8 CSV."
)


class CSVImportForm(forms.Form):
    file = forms.FileField(label="CSV file", help_text=CSV_HELP)

    def clean_file(self):
        upload = self.cleaned_data.get("file")
        if upload is None:
            return upload
        name = (upload.name or "").lower()
        if not name.endswith(".csv"):
            raise forms.ValidationError("Please upload a .csv file.")
        max_bytes = settings.IMPORT_MAX_FILE_BYTES
        if upload.size > max_bytes:
            raise forms.ValidationError(
                f"File is too large (limit {max_bytes // 1024} KiB)."
            )
        return upload
