"""Member views: registration, self-service pages, staff management.

Object-ownership rule: every "my ..." page derives its objects from
``request.user`` -- never from URL parameters -- so a member cannot reach
another member's data by editing the URL (IDOR).
"""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views import View
from django.views.generic import DetailView, FormView, ListView, TemplateView

from apps.catalog.views import StaffRequiredMixin
from apps.finance.models import Fine, FineStatus
from apps.finance.services import member_outstanding_total
from apps.finance.views import PaymentReceiptView as _BasePaymentReceiptView
from apps.members import services
from apps.members.forms import (
    ExtendMembershipForm,
    MemberProfileSelfForm,
    MemberRegistrationForm,
    MemberStaffEditForm,
)
from apps.members.models import MemberProfile
from apps.notifications.models import NotificationLog


class MemberRegisterView(FormView):
    """Open registration. Creates User + MemberProfile and logs the new member in."""

    template_name = "registration/register.html"
    form_class = MemberRegistrationForm

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            messages.info(request, "You already have an account.")
            return redirect("my-profile")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            profile = services.register_member(
                username=data["username"],
                email=data["email"],
                password=data["password1"],
                first_name=data.get("first_name") or "",
                last_name=data.get("last_name") or "",
                phone=data.get("phone") or "",
                address=data.get("address") or "",
            )
        except Exception:
            # Username race etc. Re-show the form with a safe message.
            form.add_error(None, "Registration could not be completed; please review and retry.")
            return render(self.request, self.template_name, {"form": form})
        login(self.request, profile.user)
        messages.success(
            self.request,
            f"Welcome to the library! Your card number is {profile.card_number}.",
        )
        return redirect("my-card")


class MyProfileView(LoginRequiredMixin, TemplateView):
    template_name = "members/my_profile.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        profile = services.profile_for_user(self.request.user)
        context["profile"] = profile
        context["form"] = context.get("form") or MemberProfileSelfForm(instance=profile)
        return context

    def post(self, request, *args, **kwargs):
        profile = services.profile_for_user(request.user)
        if profile is None:
            messages.error(request, "No member profile is linked to this account.")
            return redirect("home")
        form = MemberProfileSelfForm(request.POST, instance=profile)
        if form.is_valid():
            form.save()
            messages.success(request, "Your contact details were saved.")
            return redirect("my-profile")
        return render(request, self.template_name, {"profile": profile, "form": form})


class MyCardView(LoginRequiredMixin, TemplateView):
    template_name = "members/my_card.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["profile"] = services.profile_for_user(self.request.user)
        return context


class MyLoansView(LoginRequiredMixin, ListView):
    template_name = "members/my_loans.html"
    context_object_name = "loans"
    paginate_by = 20

    def get_queryset(self):
        profile = services.profile_for_user(self.request.user)
        if profile is None:
            return MemberProfile.objects.none()
        return profile.loans.select_related("copy", "copy__book", "copy__book__publisher").order_by(
            "-issued_at"
        )


class MyReservationsView(LoginRequiredMixin, ListView):
    template_name = "members/my_reservations.html"
    context_object_name = "reservations"
    paginate_by = 20

    def get_queryset(self):
        profile = services.profile_for_user(self.request.user)
        if profile is None:
            return MemberProfile.objects.none()
        return profile.reservations.select_related("book").order_by("created_at")


class MyFinesView(LoginRequiredMixin, ListView):
    template_name = "members/my_fines.html"
    context_object_name = "fines"
    paginate_by = 20

    def get_queryset(self):
        profile = services.profile_for_user(self.request.user)
        if profile is None:
            return Fine.objects.none()
        return (
            Fine.objects.filter(loan__member=profile)
            .exclude(status=FineStatus.VOIDED)
            .select_related("loan__copy__book")
            .order_by("-assessed_at")
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        profile = services.profile_for_user(self.request.user)
        context["outstanding_total"] = member_outstanding_total(profile) if profile else 0
        return context


# ---------------------------------------------------------------------------
# Staff management
# ---------------------------------------------------------------------------
class MemberListView(StaffRequiredMixin, ListView):
    template_name = "members/member_list.html"
    context_object_name = "members"
    paginate_by = 25

    def get_queryset(self):
        queryset = MemberProfile.objects.select_related("user")
        q = (self.request.GET.get("q") or "").strip()
        if q:
            queryset = queryset.filter(
                Q(user__username__icontains=q)
                | Q(user__first_name__icontains=q)
                | Q(user__last_name__icontains=q)
                | Q(card_number__icontains=q)
                | Q(user__email__icontains=q)
            )
        status = self.request.GET.get("status")
        today = timezone.localdate()
        if status == "active":
            queryset = queryset.filter(status="active").exclude(membership_expires_on__lt=today)
        elif status == "suspended":
            queryset = queryset.filter(status="suspended")
        elif status == "expired":
            queryset = queryset.filter(membership_expires_on__lt=today)
        return queryset


class MemberDetailView(StaffRequiredMixin, DetailView):
    model = MemberProfile
    template_name = "members/member_detail.html"
    context_object_name = "member"

    def get_queryset(self):
        return MemberProfile.objects.select_related("user")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        member = self.object
        context["active_loans"] = member.loans.filter(returned_at__isnull=True).select_related(
            "copy__book"
        )
        context["loan_history"] = member.loans.select_related("copy__book").order_by("-issued_at")[
            :10
        ]
        context["reservations"] = member.reservations.select_related("book").order_by(
            "-created_at"
        )[:10]
        context["fines"] = Fine.objects.filter(loan__member=member).select_related(
            "loan__copy__book"
        )
        context["outstanding_total"] = member_outstanding_total(member)
        context["staff_edit_form"] = MemberStaffEditForm(instance=member)
        context["extend_form"] = ExtendMembershipForm()
        return context


class MemberCreateView(StaffRequiredMixin, FormView):
    """Desk-side member registration by staff."""

    template_name = "members/member_form.html"
    form_class = MemberRegistrationForm

    def form_valid(self, form):
        data = form.cleaned_data
        try:
            profile = services.register_member(
                username=data["username"],
                email=data["email"],
                password=data["password1"],
                first_name=data.get("first_name") or "",
                last_name=data.get("last_name") or "",
                phone=data.get("phone") or "",
                address=data.get("address") or "",
            )
        except Exception:
            form.add_error(None, "Registration could not be completed; please review and retry.")
            return render(self.request, self.template_name, {"form": form})
        messages.success(
            self.request, f"Member {profile.user.username} created ({profile.card_number})."
        )
        return redirect("member-detail", pk=profile.pk)


class MemberStatusActionView(StaffRequiredMixin, View):
    """POST-only suspend/reactivate."""

    def post(self, request, pk, action, *args, **kwargs):
        member = get_object_or_404(MemberProfile, pk=pk)
        if action == "suspend":
            services.suspend_member(member, actor=request.user)
            messages.success(request, f"{member.display_name} was suspended.")
        elif action == "reactivate":
            services.reactivate_member(member, actor=request.user)
            messages.success(request, f"{member.display_name} was reactivated.")
        else:
            messages.error(request, "Unknown action.")
        return redirect("member-detail", pk=member.pk)


class MemberExtendView(StaffRequiredMixin, View):
    def post(self, request, pk, *args, **kwargs):
        member = get_object_or_404(MemberProfile, pk=pk)
        form = ExtendMembershipForm(request.POST)
        if form.is_valid():
            try:
                services.extend_membership(
                    member, years=form.cleaned_data["years"], actor=request.user
                )
            except Exception as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"Membership extended to {member.membership_expires_on}.")
        return redirect("member-detail", pk=member.pk)


class MemberEditView(StaffRequiredMixin, View):
    def post(self, request, pk, *args, **kwargs):
        member = get_object_or_404(MemberProfile, pk=pk)
        form = MemberStaffEditForm(request.POST, instance=member)
        if form.is_valid():
            form.save()
            messages.success(request, "Member details saved.")
        else:
            messages.error(request, "Could not save member details; check the values.")
        return redirect("member-detail", pk=member.pk)


class MemberDashboardView(LoginRequiredMixin, TemplateView):
    """Self-service home: membership, loans, fines, reservations at a glance.

    Every number is derived from the requesting user's own records only.
    """

    template_name = "members/dashboard.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        profile = services.profile_for_user(self.request.user)
        context["profile"] = profile
        if profile is None:
            context["active_loans"] = []
            context["overdue_count"] = 0
            context["outstanding_total"] = 0
            context["active_reservations"] = []
            context["notification_count"] = 0
            return context
        loans = profile.loans.select_related("copy__book").order_by("-issued_at")
        active = [loan for loan in loans if loan.returned_at is None]
        context["active_loans"] = active
        context["overdue_count"] = sum(1 for loan in active if loan.is_overdue)
        context["outstanding_total"] = member_outstanding_total(profile)
        context["active_reservations"] = profile.reservations.select_related("book").filter(
            status__in=["waiting", "ready"]
        )
        context["notification_count"] = NotificationLog.objects.filter(
            Q(loan__member=profile) | Q(reservation__member=profile)
        ).count()
        return context


class MyNotificationsView(LoginRequiredMixin, ListView):
    """The member's own notifications (loans and reservations they own)."""

    template_name = "members/my_notifications.html"
    context_object_name = "notifications"
    paginate_by = 20

    def get_queryset(self):
        profile = services.profile_for_user(self.request.user)
        if profile is None:
            return NotificationLog.objects.none()
        # Ownership enforced in the queryset: only rows whose loan or
        # reservation belongs to the signed-in member are ever visible.
        return (
            NotificationLog.objects.filter(Q(loan__member=profile) | Q(reservation__member=profile))
            .select_related("loan__copy__book", "loan__member", "reservation__book")
            .order_by("-created_at")
        )


class MyReceiptView(_BasePaymentReceiptView):
    """Member-facing payment receipt.

    Re-uses the shared finance view; its queryset already restricts access to
    payments recorded against the requesting member's own fines (others 404).
    """

    template_name = "finance/payment_receipt.html"
