"""Catalog views: browse, search, ISBN lookup, staff book entry."""

from django.contrib import messages
from django.contrib.admin.views.decorators import staff_member_required
from django.core.paginator import Paginator
from django.db.models import Prefetch
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme

from .forms import BookForm, ISBNSearchForm, search_books
from .models import Author, Book, normalize_isbn
from .openlibrary import (
    OpenLibraryError,
    OpenLibraryNotFound,
    fetch_book_metadata,
)

PAGE_SIZE = 12


def book_list(request):
    """Public catalog with a simple search box (paginated, N+1-free)."""
    books = Book.objects.prefetch_related("authors").all()
    books = search_books(books, request.GET.get("q", ""))

    paginator = Paginator(books, PAGE_SIZE)
    page = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "catalog/book_list.html",
        {"page": page, "query": request.GET.get("q", "")},
    )


def book_detail(request, pk):
    """One book, plus what the signed-in member can do with it."""
    book = get_object_or_404(
        Book.objects.prefetch_related(
            Prefetch("authors", queryset=Author.objects.order_by("name"))
        ),
        pk=pk,
    )
    waiting_count = book.reservations.filter(status="waiting").count()

    member_loan = None
    member_reservation = None
    member = getattr(request.user, "member", None)
    if member:
        member_loan = book.loans.filter(
            member=member, returned_at__isnull=True
        ).first()
        member_reservation = book.reservations.exclude(
            status__in=("cancelled", "expired", "fulfilled")
        ).filter(member=member).first()

    return render(
        request,
        "catalog/book_detail.html",
        {
            "book": book,
            "waiting_count": waiting_count,
            "member_loan": member_loan,
            "member_reservation": member_reservation,
        },
    )


@staff_member_required
def isbn_lookup(request):
    """Staff page: look an ISBN up on Open Library, then add the book.

    This is the one place where the project calls an external API from a
    view; every call goes through the caching layer in
    catalog.openlibrary so the API is hit at most once per ISBN per day.
    """
    search_form = ISBNSearchForm(request.GET or None)
    metadata = None
    error = None
    existing_book = None
    book_form = None

    if request.method == "GET" and search_form.is_valid():
        isbn = normalize_isbn(search_form.cleaned_data["isbn"])
        existing_book = Book.objects.filter(isbn=isbn).first()
        if existing_book:
            messages.info(
                request,
                f"ISBN {isbn} is already in the catalog — see below.",
            )
        else:
            try:
                metadata = fetch_book_metadata(isbn)
            except OpenLibraryNotFound as exc:
                error = str(exc)
            except OpenLibraryError as exc:
                error = str(exc)
            if metadata:
                book_form = BookForm(
                    initial=dict(
                        metadata,
                        author_names=", ".join(metadata["authors"]),
                        total_copies=1,
                    )
                )
                book_form.fields["isbn"].initial = isbn

    return render(
        request,
        "catalog/isbn_lookup.html",
        {
            "search_form": search_form,
            "metadata": metadata,
            "error": error,
            "existing_book": existing_book,
            "book_form": book_form,
        },
    )


@staff_member_required
def book_create(request):
    """Create a book from the prefilled form (ISBN flow or manual entry)."""
    if request.method != "POST":
        return redirect("isbn_lookup")

    form = BookForm(request.POST)
    if form.is_valid():
        book = form.save()
        messages.success(request, f"Added “{book.title}” to the catalog.")
        redirect_to = request.POST.get("next", "")
        if url_has_allowed_host_and_scheme(redirect_to, allowed_hosts=None):
            return redirect(redirect_to)
        return redirect(book.get_absolute_url())

    messages.error(request, "The book could not be saved — see the form below.")
    return render(
        request,
        "catalog/book_create.html",
        {"form": form, "search_form": ISBNSearchForm()},
    )
