"""Finance forms: payments, reversals, voids."""

from __future__ import annotations

import uuid

from django import forms

from apps.finance.models import PaymentMethod


class PaymentForm(forms.Form):
    """Amount defaults to the outstanding balance; a UUID token defeats
    duplicate submissions even across browser retries."""

    amount = forms.DecimalField(
        max_digits=8, decimal_places=2, min_value=0.01, localize=True, label="Amount"
    )
    method = forms.ChoiceField(choices=PaymentMethod.choices, initial=PaymentMethod.CASH)
    reference = forms.CharField(required=False, max_length=100, help_text="Optional receipt/reference code.")
    submission_token = forms.CharField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args, outstanding=None, **kwargs):
        super().__init__(*args, **kwargs)
        if not self.is_bound:
            self.fields["submission_token"].initial = str(uuid.uuid4())
            if outstanding is not None:
                self.fields["amount"].initial = outstanding

    def token_or_none(self):
        raw = (self.cleaned_data.get("submission_token") or "").strip()
        if not raw:
            return None
        try:
            return uuid.UUID(raw)
        except ValueError:
            return None


class ReversePaymentForm(forms.Form):
    reason = forms.CharField(max_length=200, required=True, help_text="Why is this payment being reversed?")


class VoidFineForm(forms.Form):
    reason = forms.CharField(max_length=200, required=True, help_text="Why is this fine being voided?")
