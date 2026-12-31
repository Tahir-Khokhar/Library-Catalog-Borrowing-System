"""Member-facing and staff-facing forms."""

from __future__ import annotations

from django import forms
from django.contrib.auth.forms import UserCreationForm
from django.contrib.auth.models import User

from apps.members.models import MemberProfile


class MemberRegistrationForm(UserCreationForm):
    """Self-service and staff-assisted registration (User + profile fields)."""

    email = forms.EmailField(required=True, max_length=254)
    phone = forms.CharField(required=False, max_length=32)
    address = forms.CharField(required=False, max_length=500, widget=forms.Textarea(attrs={"rows": 2}))

    class Meta(UserCreationForm.Meta):
        model = User
        fields = ("username", "email", "first_name", "last_name")

    def clean_email(self) -> str:
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if not email:
            raise forms.ValidationError("An email address is required.")
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("That email address is already registered.")
        return email


class MemberProfileSelfForm(forms.ModelForm):
    """Self-service contact-details edit. Membership state is never editable here."""

    class Meta:
        model = MemberProfile
        fields = ["phone", "address"]
        widgets = {"address": forms.Textarea(attrs={"rows": 2})}


class MemberStaffEditForm(forms.ModelForm):
    """Staff edit of membership state and contact details."""

    class Meta:
        model = MemberProfile
        fields = ["status", "membership_expires_on", "phone", "address", "staff_notes"]
        widgets = {
            "address": forms.Textarea(attrs={"rows": 2}),
            "staff_notes": forms.Textarea(attrs={"rows": 3}),
            "membership_expires_on": forms.DateInput(attrs={"type": "date"}),
        }


class ExtendMembershipForm(forms.Form):
    years = forms.IntegerField(min_value=1, max_value=5, initial=1, label="Extend by (years)")
