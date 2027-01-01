"""Circulation views: staff issue/return flows, reservations, member pages."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import DetailView, ListView, TemplateView

from apps.catalog.models import Book, CopyStatus
from apps.catalog.views import StaffRequiredMixin
from apps.circulation import services
from apps.circulation.forms import IssueBookForm, ReturnForm
from apps.circulation.models import Loan, Reservation, ReservationStatus
from apps.members.models import MemberProfile
from apps.members.services import profile_for_user
from core.exceptions import ServiceError


def _require_member_profile(request) -> MemberProfile | None:
    """Profile for the logged-in user, or None (message shown by the caller)."""
    profile = profile_for_user(request.user)
    if profile is None:
        messages.error(
            request,
            "Your account has no member profile. Please contact library staff.",
        )
    return profile


# ---------------------------------------------------------------------------
# Staff: issuing & returning
# ---------------------------------------------------------------------------
class IssueSearchView(StaffRequiredMixin, ListView):
    """Step 1: staff searches for a title with available copies."""

    template_name = "circulation/issue_search.html"
    context_object_name = "books"
    paginate_by = 20

    def get_queryset(self):
        queryset = Book.objects.live().with_availability().with_related()
        q = (self.request.GET.get("q") or "").strip()
        if q:
            queryset = queryset.filter(
                Q(title__icontains=q) | Q(authors__name__icontains=q) | Q(isbn_13__icontains=q)
            ).distinct()
        return queryset.order_by("title")


class IssueFormView(StaffRequiredMixin, TemplateView):
    """Step 2: pick a copy + member card, confirm the issue."""

    template_name = "circulation/issue_form.html"

    def dispatch(self, request, *args, **kwargs):
        self.book = get_object_or_404(Book.objects.live(), pk=kwargs["book_pk"])
        return super().dispatch(request, *args, **kwargs)

    def get(self, request, *args, **kwargs):
        form = IssueBookForm(book=self.book)
        context = {
            "book": self.book,
            "form": form,
            "available_copies": self.book.copies.filter(status=CopyStatus.AVAILABLE).count(),
        }
        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        form = IssueBookForm(request.POST, book=self.book)
        if not form.is_valid():
            return self.render_to_response(
                {
                    "book": self.book,
                    "form": form,
                    "available_copies": self.book.copies.filter(
                        status=CopyStatus.AVAILABLE
                    ).count(),
                }
            )
        try:
            loan = services.issue_book_copy(
                copy_id=form.cleaned_data["copy"].pk,
                member_id=form.member.pk,
                staff_user=request.user,
                due_on=form.cleaned_data["due_on"] or None,
            )
        except ServiceError as exc:
            messages.error(request, str(exc))
            return redirect("issue-form", book_pk=self.book.pk)
        messages.success(
            request,
            f"Issued “{loan.copy.book.title}” (copy #{loan.copy.copy_number}) to "
            f"{loan.member.display_name}, due {loan.due_on}.",
        )
        return redirect("loan-detail", pk=loan.pk)


class ReturnsQueueView(StaffRequiredMixin, ListView):
    """All active loans, newest first, with one-click return."""

    template_name = "circulation/returns_queue.html"
    context_object_name = "loans"
    paginate_by = 25

    def get_queryset(self):
        queryset = Loan.objects.filter(returned_at__isnull=True).select_related(
            "copy__book", "member__user"
        )
        q = (self.request.GET.get("q") or "").strip()
        if q:
            queryset = queryset.filter(
                Q(copy__book__title__icontains=q)
                | Q(member__card_number__icontains=q)
                | Q(member__user__username__icontains=q)
            )
        return queryset.order_by("due_on")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["return_form"] = ReturnForm()
        return context


class LoanDetailView(StaffRequiredMixin, DetailView):
    model = Loan
    template_name = "circulation/loan_detail.html"
    context_object_name = "loan"

    def get_queryset(self):
        return Loan.objects.select_related("copy__book", "member__user", "issued_by", "returned_by")


class LoanReturnView(StaffRequiredMixin, View):
    """POST-only return (never a GET)."""

    def post(self, request, pk, *args, **kwargs):
        loan = get_object_or_404(Loan, pk=pk)
        form = ReturnForm(request.POST)
        note = form.cleaned_data["note"] if form.is_valid() else ""
        try:
            loan = services.return_book_copy(loan_id=loan.pk, staff_user=request.user, note=note)
        except ServiceError as exc:
            messages.error(request, str(exc))
            return redirect("loan-detail", pk=pk)
        from apps.finance.models import Fine

        fine = Fine.objects.filter(loan=loan).first()
        if fine is not None:
            messages.warning(
                request,
                "Returned. An overdue fine was assessed — see the fine details.",
            )
            return redirect("fine-detail", pk=fine.pk)
        messages.success(request, "Loan returned successfully.")
        return redirect("returns-queue")


# ---------------------------------------------------------------------------
# Reservations
# ---------------------------------------------------------------------------
class ReservationCreateView(LoginRequiredMixin, View):
    """Member reserves a title (POST-only, object ownership = own profile)."""

    def post(self, request, book_pk, *args, **kwargs):
        profile = _require_member_profile(request)
        if profile is None:
            return redirect("home")
        try:
            reservation = services.create_reservation(book_id=book_pk, member=profile)
        except ServiceError as exc:
            messages.error(request, str(exc))
            return redirect("book-detail", pk=book_pk)
        position = reservation.queue_position
        messages.success(
            request,
            f"Reservation placed — you are number {position} in the queue."
            if position
            else "Reservation placed.",
        )
        return redirect("my-reservations")


class ReservationCancelView(LoginRequiredMixin, View):
    """Member cancels own reservation; staff may cancel any (POST-only)."""

    def post(self, request, pk, *args, **kwargs):
        profile = profile_for_user(request.user)
        try:
            if request.user.is_staff:
                services.cancel_reservation(reservation_id=pk, staff_user=request.user)
            elif profile is not None:
                services.cancel_reservation(reservation_id=pk, actor_member=profile)
            else:
                messages.error(request, "Your account has no member profile.")
                return redirect("home")
        except ServiceError as exc:
            messages.error(request, str(exc))
            return redirect("my-reservations")
        messages.success(request, "Reservation cancelled.")
        if request.user.is_staff:
            return redirect("reservations-staff")
        return redirect("my-reservations")


class MyReservationsView(LoginRequiredMixin, ListView):
    template_name = "circulation/my_reservations.html"
    context_object_name = "reservations"
    paginate_by = 20

    def get_queryset(self):
        profile = profile_for_user(self.request.user)
        if profile is None:
            return Reservation.objects.none()
        return profile.reservations.select_related("book").order_by("created_at")


class StaffReservationsView(StaffRequiredMixin, ListView):
    template_name = "circulation/reservations_staff.html"
    context_object_name = "reservations"
    paginate_by = 25

    def get_queryset(self):
        queryset = Reservation.objects.select_related("book", "member__user")
        status = self.request.GET.get("status")
        if status:
            queryset = queryset.filter(status=status)
        return queryset.order_by("created_at")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["status_filter"] = self.request.GET.get("status", "")
        context["statuses"] = ReservationStatus.choices
        return context


class ReservationsExpireView(StaffRequiredMixin, View):
    """Manual expiry run (same logic as the management command)."""

    def post(self, request, *args, **kwargs):
        expired = services.expire_ready_reservations()
        messages.success(
            request,
            f"Expiry run complete: {len(expired)} reservation(s) expired."
            if expired
            else "No reservations were past their pickup deadline.",
        )
        return redirect("reservations-staff")


class LoanRenewView(LoginRequiredMixin, View):
    """POST-only renewal: members renew their own loans; staff may renew any.

    The service enforces every policy rule; ownership is re-checked there
    (foreign loans raise NotFound, so IDs cannot be probed).
    """

    def post(self, request, pk, *args, **kwargs):
        profile = profile_for_user(request.user)
        try:
            if request.user.is_staff:
                loan = services.renew_loan(loan_id=pk, staff_user=request.user)
            elif profile is not None:
                loan = services.renew_loan(loan_id=pk, actor_member=profile)
            else:
                messages.error(request, "Your account has no member profile.")
                return redirect("home")
        except ServiceError as exc:
            messages.error(request, str(exc))
            return redirect("my-loans")
        messages.success(request, f"Loan renewed — new due date {loan.due_on}.")
        return redirect("my-loans")


class ScanView(StaffRequiredMixin, TemplateView):
    """Scan-desk page: camera scanning where the browser supports it, with a
    manual barcode entry fallback that always works (offline-friendly)."""

    template_name = "circulation/scan.html"


class ScanLookupView(StaffRequiredMixin, View):
    """Resolve a scanned/typed copy barcode to the correct next action.

    Routing by copy state: available → issue flow, on loan → the loan (for
    return), reserved → the book page (pickup), other states → a clear
    message. Unknown barcodes never 500.
    """

    def post(self, request, *args, **kwargs):
        from apps.catalog.services import find_copy_by_barcode

        barcode = (request.POST.get("barcode") or "").strip()
        copy = find_copy_by_barcode(barcode)
        if copy is None:
            messages.error(
                request,
                f"No copy found for barcode “{barcode[:32]}”. "
                "Check the label or add the copy first.",
            )
            return redirect("scan")

        if copy.status == CopyStatus.AVAILABLE:
            messages.info(
                request,
                f"Copy {copy.barcode} is available — choose the member to issue it to.",
            )
            return redirect("issue-form", book_pk=copy.book_id)
        if copy.status == CopyStatus.ON_LOAN:
            active = copy.loans.filter(returned_at__isnull=True).first()
            if active is not None:
                messages.info(request, f"Copy {copy.barcode} is on loan — ready for return.")
                return redirect("loan-detail", pk=active.pk)
        messages.warning(
            request,
            f"Copy {copy.barcode} is {copy.get_status_display()} "
            "— no circulation action available.",
        )
        return redirect("book-detail", pk=copy.book_id)
