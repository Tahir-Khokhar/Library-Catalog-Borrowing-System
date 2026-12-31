"""Circulation forms."""

from __future__ import annotations

from django import forms

from apps.catalog.models import Book, BookCopy, CopyStatus
from apps.members.models import MemberProfile


class IssueBookForm(forms.Form):
    """Issue one available copy of a chosen book to a member by card number."""

    copy = forms.ModelChoiceField(
        queryset=BookCopy.objects.none(), widget=forms.RadioSelect, label="Copy to issue"
    )
    card_number = forms.CharField(max_length=16, label="Member card number")
    due_on = forms.DateField(
        required=False,
        widget=forms.DateInput(attrs={"type": "date"}),
        label="Due date (optional — defaults to policy)",
    )

    def __init__(self, *args, book: Book | None = None, **kwargs):
        super().__init__(*args, **kwargs)
        if book is not None:
            self.fields["copy"].queryset = book.copies.filter(status=CopyStatus.AVAILABLE)
        self.member: MemberProfile | None = None

    def clean_card_number(self) -> str:
        card_number = (self.cleaned_data.get("card_number") or "").strip().upper()
        member = MemberProfile.objects.filter(card_number=card_number).select_related("user").first()
        if member is None:
            raise forms.ValidationError("No member found with that card number.")
        self.member = member
        return card_number


class ReturnForm(forms.Form):
    note = forms.CharField(required=False, max_length=200, label="Condition note (optional)")
