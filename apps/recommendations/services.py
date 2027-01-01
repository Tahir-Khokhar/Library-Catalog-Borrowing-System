"""Book recommendation service.

Two clearly-labelled strategies — no pretending:

* **content_based_tfidf** — a real trained model: scikit-learn's TF-IDF over
  each book's metadata corpus (title + summary + categories + authors),
  cosine similarity between the member's borrowing-history centroid and
  candidate books. Requires enough interaction history and corpus size;
  otherwise it refuses rather than pretending.
* **popularity_fallback (rule-based)** — deterministic borrowing-count
  ranking. It is *not* machine learning and is labelled as a rule-based
  fallback everywhere it surfaces.

Privacy: recommendations use only the requesting member's own loan history
and public catalog metadata. No other member's history is ever read, so
private borrowing behaviour cannot leak into anyone's suggestions.

Availability: every result carries the copy availability so unavailable
books are visibly "not borrowable now" instead of silently recommended.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from apps.catalog.models import Book
from apps.circulation.models import Loan

logger = logging.getLogger("library.recommendations")

# Minimum data before the TF-IDF model is trained at all. Below these
# thresholds the service falls back to the rule-based ranker (documented
# cold-start behaviour, not an error).
MIN_MEMBER_HISTORY = 1
MIN_CORPUS_BOOKS = 5
DEFAULT_LIMIT = 6

STRATEGY_CONTENT = "content_based_tfidf"
STRATEGY_POPULARITY = "popularity_fallback"


@dataclass
class RecommendationSet:
    member_id: int
    strategy: str
    reason_context: str
    items: list[dict] = field(default_factory=list)


def _member_borrowed_book_ids(member_id: int) -> set[int]:
    return set(Loan.objects.filter(member_id=member_id).values_list("copy__book_id", flat=True))


def _corpus() -> dict[int, str]:
    """Public metadata text per book (title, summary, categories, authors)."""
    books = (
        Book.objects.filter(is_archived=False)
        .prefetch_related("authors", "categories")
        .values(
            "id",
            "title",
            "summary",
            "categories__name",
            "authors__name",
        )
    )
    corpus: dict[int, list[str]] = {}
    for row in books:
        parts = corpus.setdefault(row["id"], [row["title"] or "", row["summary"] or ""])
        if row["categories__name"]:
            parts.append(row["categories__name"])
        if row["authors__name"]:
            parts.append(row["authors__name"])
    return {book_id: " ".join(parts) for book_id, parts in corpus.items()}


def _member_terms(member_id: int) -> list[str]:
    """Text profile of what the member has borrowed — their own data only.

    Titles, summaries, plus the categories and authors of borrowed books:
    category/author signal is what makes same-genre matches score highly.
    """
    loans = (
        Loan.objects.filter(member_id=member_id)
        .select_related("copy__book")
        .prefetch_related("copy__book__authors", "copy__book__categories")
    )
    terms: list[str] = []
    for loan in loans:
        book = loan.copy.book
        if book.title:
            terms.append(book.title)
        if book.summary:
            terms.append(book.summary[:500])
        for category in book.categories.all():
            terms.append(category.name)
        for author in book.authors.all():
            terms.append(author.name)
    return terms


def recommend_for_member(member_id: int, limit: int = DEFAULT_LIMIT) -> RecommendationSet:
    """Return labelled recommendations for one member.

    Falls back to the rule-based popularity ranking when there is too little
    interaction data for content-based filtering, and additionally falls back
    if scikit-learn cannot be used in this environment (documented behaviour,
    never raised to the caller).
    """
    borrowed_ids = _member_borrowed_book_ids(member_id)
    corpus = _corpus()
    history_terms = _member_terms(member_id)
    history_loans = Loan.objects.filter(member_id=member_id).count()

    # Threshold on borrowing RECORDS (not text terms): one borrowed book is
    # already enough signal for content-based matching.
    enough_history = history_loans >= MIN_MEMBER_HISTORY
    enough_corpus = len(corpus) >= MIN_CORPUS_BOOKS

    if enough_history and enough_corpus:
        try:
            return _content_based(member_id, borrowed_ids, corpus, history_terms, limit)
        except Exception:  # noqa: BLE001 - ML path degrades to the fallback
            logger.warning("Content-based recommendation failed; using fallback.", exc_info=True)

    return _popularity_fallback(member_id, borrowed_ids, limit)


def _candidate_books(borrowed_ids: set[int]) -> Book.queryset:  # type: ignore[name-defined]
    return (
        Book.objects.filter(is_archived=False)
        .exclude(id__in=borrowed_ids)
        .with_availability()
        .order_by("title")
    )


def _content_based(
    member_id: int,
    borrowed_ids: set[int],
    corpus: dict[int, str],
    history_terms: list[str],
    limit: int,
) -> RecommendationSet:
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity

    candidates = list(_candidate_books(borrowed_ids))
    if not candidates:
        return RecommendationSet(
            member_id, STRATEGY_CONTENT, "You have borrowed everything relevant so far.", []
        )

    candidate_ids = [book.id for book in candidates]
    documents = [corpus.get(book_id, "") for book_id in candidate_ids]
    vectorizer = TfidfVectorizer(stop_words="english", max_features=5000)
    book_matrix = vectorizer.fit_transform(documents + history_terms)
    book_vectors = book_matrix[: len(documents)]
    # mean() on a sparse matrix returns np.matrix, which sklearn 1.8+ rejects.
    profile_vector = np.asarray(book_matrix[len(documents) :].mean(axis=0))

    similarities = cosine_similarity(profile_vector, book_vectors).ravel()
    ranked = sorted(zip(candidate_ids, similarities, strict=True), key=lambda pair: -pair[1])

    by_id = {book.id: book for book in candidates}
    items: list[dict] = []
    for book_id, score in ranked:
        if score <= 0:
            break
        book = by_id[book_id]
        items.append(
            {
                "book": book,
                "score": round(float(score), 4),
                "explanation": _explain_content(book, history_terms),
            }
        )
        if len(items) >= limit:
            break

    return RecommendationSet(
        member_id,
        STRATEGY_CONTENT,
        f"Content-based matches from your {len(history_terms)} borrowing record(s).",
        items,
    )


def _explain_content(book: Book, history_terms: list[str]) -> str:
    """Human-readable reason: shared category/author words with the member's
    own history (no other member's data is consulted)."""
    haystack = " ".join(history_terms).lower()
    shared = []
    for author in book.authors.all():
        if author.name.lower() in haystack:
            shared.append(f"author {author.name}")
    for category in book.categories.all():
        if category.name.lower() in haystack:
            shared.append(f"category “{category.name}”")
    if shared:
        return "Matches your reading history: " + ", ".join(shared[:2]) + "."
    return "Similar themes to books you have borrowed."


def _popularity_fallback(member_id: int, borrowed_ids: set[int], limit: int) -> RecommendationSet:
    candidates = list(
        Book.objects.filter(is_archived=False)
        .exclude(id__in=borrowed_ids)
        .with_availability()
        .order_by("-borrow_count", "title")[:limit]
    )
    items = [
        {
            "book": book,
            "score": None,
            "explanation": "Popular in this library (rule-based ranking, not personalised ML).",
        }
        for book in candidates
    ]
    return RecommendationSet(
        member_id,
        STRATEGY_POPULARITY,
        "New members start with library-wide favourites; personalised matches "
        "appear once you have borrowed a few books.",
        items,
    )


def evaluate_leave_one_out(member_id: int, k: int = DEFAULT_LIMIT) -> float | None:
    """Leave-one-out hit-rate for members with enough history.

    Hides the member's most recent loan and checks whether that book appears
    in the top-k content-based recommendations for the remaining history.
    Returns ``None`` when there is insufficient data to evaluate honestly.
    """
    recent = (
        Loan.objects.filter(member_id=member_id)
        .select_related("copy__book")
        .order_by("-issued_at")[:1]
    )
    recent_loans = list(recent)
    if len(recent_loans) == 0:
        return None
    held_out_book_id = recent_loans[0].copy.book_id
    history_count = Loan.objects.filter(member_id=member_id).count()
    if history_count < MIN_MEMBER_HISTORY + 1:
        return None

    corpus = _corpus()
    if len(corpus) < MIN_CORPUS_BOOKS:
        return None

    history_terms = [terms for terms in _member_terms_minus_last(member_id)]
    if len(history_terms) < MIN_MEMBER_HISTORY:
        return None

    borrowed_ids = _member_borrowed_book_ids(member_id) - {held_out_book_id}
    try:
        import numpy as np
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.metrics.pairwise import cosine_similarity
    except ImportError:  # pragma: no cover - pinned dependency, defensive
        return None

    candidate_books = list(Book.objects.filter(is_archived=False).exclude(id__in=borrowed_ids))
    if held_out_book_id not in {book.id for book in candidate_books}:
        return None
    documents = [corpus.get(book.id, book.title) for book in candidate_books]
    vectorizer = TfidfVectorizer(stop_words="english", max_features=5000)
    matrix = vectorizer.fit_transform(documents + history_terms)
    profile = np.asarray(matrix[len(documents) :].mean(axis=0))
    scores = cosine_similarity(profile, matrix[: len(documents)]).ravel()
    ranked_ids = [
        candidate_books[i].id
        for i in sorted(range(len(candidate_books)), key=lambda i: -scores[i])[:k]
    ]
    return 1.0 if held_out_book_id in ranked_ids else 0.0


def _member_terms_minus_last(member_id: int) -> list[str]:
    """Same profile as :func:`_member_terms` minus the most recent loan."""
    loans = (
        Loan.objects.filter(member_id=member_id)
        .select_related("copy__book")
        .prefetch_related("copy__book__authors", "copy__book__categories")
        .order_by("-issued_at")[1:]
    )  # hide the most recent loan
    terms: list[str] = []
    for loan in loans:
        book = loan.copy.book
        if book.title:
            terms.append(book.title)
        if book.summary:
            terms.append(book.summary[:500])
        for category in book.categories.all():
            terms.append(category.name)
        for author in book.authors.all():
            terms.append(author.name)
    return terms


def library_recommendation_stats() -> dict:
    """Small coverage snapshot for the dashboard (honest sparse-data view)."""
    borrowed_book_count = Book.objects.filter(copies__loans__isnull=False).distinct().count()
    return {
        "corpus_books": Book.objects.filter(is_archived=False).count(),
        "books_with_loans": borrowed_book_count,
        "active_members_with_history": Loan.objects.values("member_id").distinct().count(),
    }
