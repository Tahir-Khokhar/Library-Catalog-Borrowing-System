"""Finance views: fine list, payment posting, reversals, receipts."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import DetailView, ListView

from apps.catalog.views import StaffRequiredMixin
from apps.finance import services
from apps.finance.forms import PaymentForm, ReversePaymentForm, VoidFineForm
from apps.finance.models import Fine, FineStatus, Payment
from core.exceptions import ServiceError

PAGE_SIZE = 25


class FineListView(StaffRequiredMixin, ListView):
    template_name = "finance/fine_list.html"
    context_object_name = "fines"
    paginate_by = PAGE_SIZE

    def get_queryset(self):
        queryset = Fine.objects.select_related("loan__copy__book", "loan__member__user")
        status = self.request.GET.get("status")
        if status and status in FineStatus.values:
            queryset = queryset.filter(status=status)
        q = (self.request.GET.get("q") or "").strip()
        if q:
            queryset = queryset.filter(fine_member_filter(q))
        return queryset.order_by("-assessed_at")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["status_filter"] = self.request.GET.get("status", "")
        context["statuses"] = FineStatus.choices
        context["search_query"] = self.request.GET.get("q", "")
        return context


def fine_member_filter(q: str):
    return (
        Q(loan__member__user__username__icontains=q)
        | Q(loan__member__card_number__icontains=q)
        | Q(loan__copy__book__title__icontains=q)
    )


class FineDetailView(StaffRequiredMixin, DetailView):
    model = Fine
    template_name = "finance/fine_detail.html"
    context_object_name = "fine"

    def get_queryset(self):
        return Fine.objects.select_related("loan__copy__book", "loan__member__user")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        fine = self.object
        context["payments"] = fine.payments.select_related("recorded_by", "reverses")
        context["outstanding"] = fine.outstanding_amount()
        context["payment_form"] = PaymentForm(outstanding=context["outstanding"])
        context["void_form"] = VoidFineForm()
        context["reverse_form"] = ReversePaymentForm()
        return context


class FinePayView(StaffRequiredMixin, View):
    """POST-only payment posting with duplicate-submission protection."""

    def post(self, request, pk, *args, **kwargs):
        fine = get_object_or_404(Fine, pk=pk)
        outstanding = fine.outstanding_amount()
        form = PaymentForm(request.POST, outstanding=outstanding)
        if not form.is_valid():
            messages.error(request, "Payment form was invalid; no payment was recorded.")
            return redirect("fine-detail", pk=pk)
        try:
            payment, created = services.record_fine_payment(
                fine=fine,
                amount=form.cleaned_data["amount"],
                method=form.cleaned_data["method"],
                staff_user=request.user,
                submission_token=form.token_or_none(),
                reference=form.cleaned_data["reference"],
            )
        except ServiceError as exc:
            messages.error(request, str(exc))
            return redirect("fine-detail", pk=pk)
        if not created:
            messages.info(request, "That payment was already recorded (duplicate submit ignored).")
        else:
            messages.success(request, f"Payment of {payment.amount} recorded.")
        return redirect("payment-receipt", pk=payment.pk)


class FineVoidView(StaffRequiredMixin, View):
    def post(self, request, pk, *args, **kwargs):
        fine = get_object_or_404(Fine, pk=pk)
        form = VoidFineForm(request.POST)
        if not form.is_valid():
            messages.error(request, "A reason is required to void a fine.")
            return redirect("fine-detail", pk=pk)
        try:
            services.void_fine(
                fine=fine, reason=form.cleaned_data["reason"], staff_user=request.user
            )
        except ServiceError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Fine voided.")
        return redirect("fine-detail", pk=pk)


class PaymentReverseView(StaffRequiredMixin, View):
    def post(self, request, pk, *args, **kwargs):
        payment = get_object_or_404(Payment.objects.select_related("fine"), pk=pk)
        form = ReversePaymentForm(request.POST)
        if not form.is_valid():
            messages.error(request, "A reason is required for a reversal.")
            return redirect("fine-detail", pk=payment.fine_id)
        try:
            reversal = services.reverse_payment(
                payment=payment, reason=form.cleaned_data["reason"], staff_user=request.user
            )
        except ServiceError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, "Payment reversed (ledger entry appended).")
        return redirect("fine-detail", pk=reversal.fine_id)


class PaymentReceiptView(LoginRequiredMixin, DetailView):
    """Printable receipt for one ledger entry (never edited afterwards).

    Access: the member who owes the fine, or library staff. Other members get
    a 404 that does not confirm the receipt's existence.
    """

    model = Payment
    template_name = "finance/payment_receipt.html"
    context_object_name = "payment"

    def get_queryset(self):
        user = self.request.user
        queryset = Payment.objects.select_related(
            "fine__loan__copy__book", "fine__loan__member__user", "recorded_by", "reverses"
        )
        if user.is_staff:
            return queryset
        return queryset.filter(fine__loan__member__user=user)


class FinesAssessView(StaffRequiredMixin, View):
    """POST-only batch assessment (same logic as the management command)."""

    def post(self, request, *args, **kwargs):
        assessed = services.assess_overdue_fines(assessed_by=request.user)
        messages.success(
            request,
            f"Assessment complete: {len(assessed)} fine(s) created or updated."
            if assessed
            else "No new overdue fines to assess.",
        )
        return redirect("fines")
