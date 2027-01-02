"""Catalog views: public browsing plus staff CRUD, archival, ISBN lookup."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.db.models import Count, Q
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import DetailView, FormView, ListView, TemplateView

from apps.catalog import ai_enrichment, services
from apps.catalog.forms import BookCopyForm, BookForm, BookLookupForm, CopyStatusForm
from apps.catalog.isbn import ISBNError
from apps.catalog.models import Author, Book, BookCopy, Category, CopyStatus
from apps.catalog.nl_search import looks_like_isbn, parse_query
from apps.catalog.openlibrary import lookup_book_by_isbn
from apps.catalog.qr import qr_png_bytes
from apps.members.models import MemberProfile
from apps.members.services import profile_for_user as services_profile_for_user
from core.exceptions import ExternalServiceError, ServiceError

PAGE_SIZE = 20


class StaffRequiredMixin(LoginRequiredMixin):
    """Every staff page requires login + is_staff; otherwise 403, not a leak."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not request.user.is_staff:
            return self.handle_no_permission()
        return super().dispatch(request, *args, **kwargs)


class BookListView(ListView):
    """Public catalog with search, filters and pagination."""

    template_name = "catalog/book_list.html"
    context_object_name = "books"
    paginate_by = PAGE_SIZE

    def get_queryset(self):
        show_archived = self.request.user.is_staff and self.request.GET.get("archived") == "1"
        queryset = Book.objects.all() if show_archived else Book.objects.live()
        queryset = queryset.with_related().with_availability()

        q = (self.request.GET.get("q") or "").strip()
        self._nl_notes = []
        if q:
            if looks_like_isbn(q):
                queryset = queryset.filter(
                    Q(isbn_13__icontains=q.replace("-", ""))
                    | Q(isbn_10__icontains=q.replace("-", ""))
                ).distinct()
            else:
                parsed = parse_query(q)
                self._nl_notes = parsed.notes
                queryset = self._apply_nl_query(queryset, q, parsed)

        category_id = self.request.GET.get("category")
        if category_id and category_id.isdigit():
            queryset = queryset.filter(categories__id=int(category_id)).distinct()

        author_id = self.request.GET.get("author")
        if author_id and author_id.isdigit():
            queryset = queryset.filter(authors__id=int(author_id)).distinct()

        if self.request.GET.get("available") == "1":
            queryset = queryset.filter(available_copies__gt=0)

        return queryset.order_by("title")

    def _apply_nl_query(self, queryset, raw_query, parsed):
        """Apply the parsed natural-language query to real database rows.

        Term matching keeps the original behaviour (title/subtitle/author/
        ISBN icontains) extended with category and summary matching; every
        structured part (years, availability, author) becomes a database
        filter. Nothing is ever synthesised by the parser.
        """
        terms = parsed.terms or [raw_query.lower()]
        for term in terms[:5]:
            queryset = queryset.filter(
                Q(title__icontains=term)
                | Q(subtitle__icontains=term)
                | Q(authors__name__icontains=term)
                | Q(categories__name__icontains=term)
                | Q(summary__icontains=term)
            )
        if parsed.year_from is not None:
            queryset = queryset.filter(publication_year__gte=parsed.year_from)
        if parsed.year_to is not None:
            queryset = queryset.filter(publication_year__lte=parsed.year_to)
        if parsed.author_name:
            queryset = queryset.filter(authors__name__icontains=parsed.author_name)
        if parsed.available_only:
            queryset = queryset.filter(available_copies__gt=0)
        return queryset.distinct()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        params = self.request.GET
        context["search_query"] = params.get("q", "")
        context["nl_notes"] = getattr(self, "_nl_notes", [])
        context["selected_category"] = params.get("category", "")
        context["selected_author"] = params.get("author", "")
        context["available_only"] = params.get("available") == "1"
        context["show_archived"] = params.get("archived") == "1"
        context["categories"] = Category.objects.order_by("name")
        context["authors"] = Author.objects.order_by("name")
        context["filter_params"] = params.copy()
        if "page" in context["filter_params"]:
            del context["filter_params"]["page"]

        # Homepage sections (only when browsing, not while searching/filtering).
        browsing = not (
            params.get("q")
            or params.get("category")
            or params.get("author")
            or params.get("available") == "1"
            or params.get("archived") == "1"
        )
        context["show_hero"] = browsing
        if browsing:
            context["category_chips"] = (
                Category.objects.filter(books__is_archived=False)
                .annotate(live_books=Count("books", distinct=True))
                .filter(live_books__gt=0)
                .order_by("-live_books", "name")[:10]
            )
            context["popular_books"] = (
                Book.objects.live()
                .with_related()
                .with_availability()
                .order_by("-borrow_count", "title")[:6]
            )
            context["recent_books"] = (
                Book.objects.live()
                .with_related()
                .with_availability()
                .order_by("-created_at", "-id")[:6]
            )
        return context


class BookDetailView(DetailView):
    model = Book
    template_name = "catalog/book_detail.html"
    context_object_name = "book"

    def get_queryset(self):
        queryset = Book.objects.all().with_related().with_availability()
        if not (self.request.user.is_authenticated and self.request.user.is_staff):
            queryset = queryset.live()
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        book = self.object
        copies = book.copies.order_by("copy_number")
        context["available_count"] = copies.filter(status=CopyStatus.AVAILABLE).count()
        context["total_copies"] = copies.count()
        if self.request.user.is_authenticated and self.request.user.is_staff:
            context["copies"] = copies
            context["copy_status_form"] = CopyStatusForm()
        else:
            context["copies"] = None
        member = self._member_profile()
        context["member"] = member
        context["has_active_reservation"] = (
            member is not None
            and book.reservations.filter(member=member, status__in=["waiting", "ready"]).exists()
        )
        context["can_reserve"] = (
            member is not None
            and not context["has_active_reservation"]
            and context["available_count"] == 0
        )
        return context

    def _member_profile(self) -> MemberProfile | None:
        user = self.request.user
        if not user.is_authenticated:
            return None
        return MemberProfile.objects.filter(user=user).first()


class BookLookupView(PermissionRequiredMixin, FormView):
    """Add a book, optionally prefilled from Open Library.

    * ``GET ?isbn=...`` (explicit staff action) performs the lookup and
      pre-fills the book form; results are cached. Rendering this page never
      triggers a network call by itself.
    * ``POST`` of the book form creates the book via the service layer.
    """

    permission_required = "catalog.add_book"
    template_name = "catalog/book_lookup.html"

    def get(self, request, *args, **kwargs):
        lookup_result = None
        lookup_error = None
        book_form = BookForm()

        raw_isbn = request.GET.get("isbn", "")
        if raw_isbn:
            lookup_form = BookLookupForm(initial={"isbn": raw_isbn})
            try:
                lookup_result = lookup_book_by_isbn(raw_isbn)
                if not lookup_result.get("found"):
                    messages.info(
                        request,
                        "No Open Library record was found for that ISBN. "
                        "You can still add the book manually.",
                    )
                else:
                    book_form = BookForm(initial=self._initial_from_lookup(lookup_result))
            except ISBNError as exc:
                lookup_error = str(exc)
            except ExternalServiceError:
                lookup_error = (
                    "The Open Library service is currently unavailable. "
                    "You can still add the book manually."
                )
        else:
            lookup_form = BookLookupForm()

        context = {
            "lookup_form": lookup_form,
            "book_form": book_form,
            "lookup_result": lookup_result,
            "lookup_error": lookup_error,
            "is_create": True,
        }
        return self.render_to_response(context)

    @staticmethod
    def _initial_from_lookup(result: dict) -> dict:
        initial = {
            "title": result.get("title") or "",
            "subtitle": result.get("subtitle") or "",
            "publication_year": result.get("publication_year"),
            "summary": result.get("summary") or "",
            "cover_url": result.get("cover_url") or "",
        }
        if result.get("isbn13"):
            initial["isbn_13"] = result["isbn13"]
        if result.get("isbn10"):
            initial["isbn_10"] = result["isbn10"]
        authors = result.get("authors") or []
        if authors:
            initial["authors"] = "; ".join(authors)
        if result.get("publisher"):
            initial["publisher_name"] = result["publisher"]
        return initial

    def post(self, request, *args, **kwargs):
        form = BookForm(request.POST)
        if not form.is_valid():
            return render(
                request,
                self.template_name,
                {"lookup_form": BookLookupForm(), "book_form": form, "is_create": True},
            )
        data = form.cleaned_data
        try:
            book = services.create_book(
                title=data["title"],
                subtitle=data.get("subtitle") or "",
                authors=_split(data.get("authors")),
                publisher=data.get("publisher_name") or None,
                categories=_split(data.get("categories")),
                publication_year=data.get("publication_year"),
                summary=data.get("summary") or "",
                cover_url=data.get("cover_url") or "",
                isbn_10=data.get("isbn_10") or None,
                isbn_13=data.get("isbn_13") or None,
                copies=data.get("initial_copies") or 0,
                actor=request.user,
            )
        except ServiceError as exc:
            form.add_error(None, str(exc))
            return render(
                request,
                self.template_name,
                {"lookup_form": BookLookupForm(), "book_form": form, "is_create": True},
            )
        messages.success(request, f"“{book.title}” was added to the catalog.")
        return redirect("book-detail", pk=book.pk)


class BookUpdateView(PermissionRequiredMixin, TemplateView):
    permission_required = "catalog.change_book"
    template_name = "catalog/book_form.html"

    def get_book(self) -> Book:
        return get_object_or_404(Book, pk=self.kwargs["pk"])

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        book = self.get_book()
        context["form"] = context.get("form") or BookForm(initial=_initial_from_book(book))
        context["book"] = book
        context["is_create"] = False
        return context

    def post(self, request, *args, **kwargs):
        book = self.get_book()
        form = BookForm(request.POST, instance=book)
        if not form.is_valid():
            return render(
                request, self.template_name, {"form": form, "book": book, "is_create": False}
            )
        data = form.cleaned_data
        try:
            services.update_book(
                book,
                actor=request.user,
                title=data["title"],
                subtitle=data.get("subtitle") or "",
                authors=_split(data.get("authors")),
                publisher=data.get("publisher_name") or None,
                categories=_split(data.get("categories")),
                publication_year=data.get("publication_year"),
                summary=data.get("summary") or "",
                cover_url=data.get("cover_url") or "",
                isbn_10=data.get("isbn_10") or None,
                isbn_13=data.get("isbn_13") or None,
            )
        except ServiceError as exc:
            form.add_error(None, str(exc))
            return render(
                request, self.template_name, {"form": form, "book": book, "is_create": False}
            )
        messages.success(request, "Book details were saved.")
        return redirect("book-detail", pk=book.pk)


class BookMetadataSuggestView(PermissionRequiredMixin, View):
    """AI metadata suggestions for a book (staff only, JSON, never writes).

    Suggestions are advisory: the form fills them in for librarian review,
    and only saving the standard edit form changes the book.
    """

    permission_required = "catalog.change_book"

    def post(self, request, pk, *args, **kwargs):
        book = get_object_or_404(Book, pk=pk)
        try:
            suggestions = ai_enrichment.suggest_metadata(book=book, actor=request.user)
        except ai_enrichment.EnrichmentNotConfiguredError as exc:
            return JsonResponse({"state": "error", "message": str(exc)}, status=501)
        except ai_enrichment.EnrichmentUnavailableError as exc:
            return JsonResponse({"state": "error", "message": str(exc)}, status=503)
        return JsonResponse({"state": "ok", "suggestions": suggestions})


def _split(value: str | None) -> list[str]:
    return [part.strip() for part in (value or "").split(";") if part.strip()]


def _initial_from_book(book: Book) -> dict:
    return {
        "title": book.title,
        "subtitle": book.subtitle,
        "isbn_10": book.isbn_10 or "",
        "isbn_13": book.isbn_13 or "",
        "publication_year": book.publication_year,
        "summary": book.summary,
        "cover_url": book.cover_url,
        "authors": "; ".join(a.name for a in book.authors.all()),
        "publisher_name": book.publisher.name if book.publisher else "",
        "categories": "; ".join(c.name for c in book.categories.all()),
    }


class BookArchiveView(StaffRequiredMixin, View):
    """POST-only archival toggle (GET requests never mutate state)."""

    def post(self, request, pk, *args, **kwargs):
        book = get_object_or_404(Book, pk=pk)
        if book.is_archived:
            services.restore_book(book, actor=request.user)
            messages.success(request, f"“{book.title}” was restored to the catalog.")
            return redirect("book-detail", pk=book.pk)
        services.archive_book(book, actor=request.user)
        messages.success(request, f"“{book.title}” was archived and hidden from the catalog.")
        return redirect("book-detail", pk=book.pk)


class BookCopyCreateView(StaffRequiredMixin, View):
    def post(self, request, pk, *args, **kwargs):
        book = get_object_or_404(Book, pk=pk)
        form = BookCopyForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Could not add the copy; check the form values.")
            return redirect("book-detail", pk=book.pk)
        try:
            copy = services.create_copy(
                book,
                condition=form.cleaned_data["condition"],
                notes=form.cleaned_data["notes"],
                actor=request.user,
            )
        except ServiceError as exc:
            messages.error(request, str(exc))
            return redirect("book-detail", pk=book.pk)
        messages.success(request, f"Copy #{copy.copy_number} added ({copy.barcode}).")
        return redirect("book-detail", pk=book.pk)


class CopyStatusUpdateView(StaffRequiredMixin, View):
    def post(self, request, pk, *args, **kwargs):
        copy = get_object_or_404(BookCopy.objects.select_related("book"), pk=pk)
        form = CopyStatusForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Invalid status change.")
            return redirect("book-detail", pk=copy.book_id)
        try:
            services.set_copy_status(copy, form.cleaned_data["status"], actor=request.user)
        except ServiceError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Copy #{copy.copy_number} status updated.")
        return redirect("book-detail", pk=copy.book_id)


class CopyQRView(StaffRequiredMixin, View):
    """PNG QR code encoding a copy's barcode (identifier only)."""

    def get(self, request, pk, *args, **kwargs):
        copy = get_object_or_404(BookCopy.objects.select_related("book"), pk=pk)
        png = qr_png_bytes(copy.barcode)
        response = HttpResponse(png, content_type="image/png")
        response["Content-Disposition"] = f'inline; filename="qr-{copy.barcode}.png"'
        return response


class CopyLabelView(StaffRequiredMixin, TemplateView):
    """Printable identification label for one physical copy."""

    template_name = "catalog/copy_label.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["copy"] = get_object_or_404(
            BookCopy.objects.select_related("book"), pk=self.kwargs["pk"]
        )
        return context


class BookLabelsView(StaffRequiredMixin, TemplateView):
    """Printable label sheet for every copy of a book."""

    template_name = "catalog/book_labels.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        book = get_object_or_404(Book.objects.with_related(), pk=self.kwargs["pk"])
        context["book"] = book
        context["copies"] = book.copies.order_by("copy_number")
        return context


class MemberCardQRView(LoginRequiredMixin, View):
    """QR of the logged-in member's own card number (login required; the QR
    encodes the identifier only — no personal data)."""

    def get(self, request, *args, **kwargs):
        profile = services_profile_for_user(request.user)
        if profile is None:
            raise Http404("No member profile for this account.")
        png = qr_png_bytes(profile.card_number, box_size=6)
        response = HttpResponse(png, content_type="image/png")
        response["Content-Disposition"] = 'inline; filename="my-card-qr.png"'
        return response
