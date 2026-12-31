"""Staff-only CSV import workflow: upload → preview → explicit commit."""

from __future__ import annotations

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import DetailView, TemplateView

from apps.catalog.views import StaffRequiredMixin
from apps.imports.forms import CSVImportForm
from apps.imports.models import ImportBatch
from apps.imports.services import run_commit, run_preview
from core.exceptions import ServiceError


class ImportHomeView(StaffRequiredMixin, TemplateView):
    """Upload form plus recent batches."""

    template_name = "imports/import_home.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["form"] = context.get("form") or CSVImportForm()
        context["batches"] = ImportBatch.objects.order_by("-created_at")[:20]
        return context

    def post(self, request, *args, **kwargs):
        form = CSVImportForm(request.POST, request.FILES)
        if not form.is_valid():
            context = self.get_context_data()
            context["form"] = form
            return self.render_to_response(context)
        try:
            batch = run_preview(uploaded_file=request.FILES["file"], staff_user=request.user)
        except ServiceError as exc:
            form.add_error("file", str(exc))
            context = self.get_context_data()
            context["form"] = form
            return self.render_to_response(context)
        messages.success(
            request,
            "Preview ready — review the row errors below before committing.",
        )
        return redirect("import-detail", pk=batch.pk)


class ImportDetailView(StaffRequiredMixin, DetailView):
    model = ImportBatch
    template_name = "imports/import_detail.html"
    context_object_name = "batch"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        summary = self.object.summary or {}
        context["valid_rows"] = summary.get("rows", [])
        context["row_errors"] = summary.get("row_errors", [])
        context["created_count"] = summary.get("created")
        context["updated_count"] = summary.get("updated")
        return context


class ImportCommitView(StaffRequiredMixin, View):
    """Explicit, POST-only commit of a previewed batch (atomic)."""

    def post(self, request, pk, *args, **kwargs):
        batch = get_object_or_404(ImportBatch, pk=pk)
        try:
            batch = run_commit(batch_id=batch.pk, staff_user=request.user)
        except ServiceError as exc:
            messages.error(request, str(exc))
            return redirect("import-detail", pk=pk)
        messages.success(
            request,
            f"Import committed: {batch.summary.get('created', 0)} created, "
            f"{batch.summary.get('updated', 0)} updated.",
        )
        return redirect("import-detail", pk=batch.pk)
