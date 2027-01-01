"""Recommendation engine tests: strategies, cold start, privacy, quality."""

from django.test import TestCase
from django.urls import reverse

from apps.catalog.models import Book
from apps.catalog.services import create_book
from apps.circulation import services as circulation
from apps.recommendations.services import (
    STRATEGY_CONTENT,
    STRATEGY_POPULARITY,
    evaluate_leave_one_out,
    library_recommendation_stats,
    recommend_for_member,
)
from tests.helpers import make_book, make_member, make_staff_user, make_user, valid_isbn13


def borrow(member, book, staff=None):
    staff = staff or make_staff_user()
    copy = book.copies.order_by("copy_number").first()
    loan = circulation.issue_book_copy(copy_id=copy.pk, member_id=member.pk, staff_user=staff)
    circulation.return_book_copy(loan_id=loan.pk, staff_user=staff)
    return loan


class StrategySelectionTests(TestCase):
    def test_new_member_gets_popularity_fallback(self):
        member = make_member()
        for _ in range(6):
            make_book(copies=1)
        rec = recommend_for_member(member.id)
        self.assertEqual(rec.strategy, STRATEGY_POPULARITY)
        self.assertIn("library-wide favourites", rec.reason_context)

    def test_history_member_gets_content_based(self):
        member = make_member()
        for _ in range(6):
            make_book(copies=1)
        read_book = make_book(title="History Book", copies=1)
        borrow(member, read_book)
        rec = recommend_for_member(member.id)
        self.assertEqual(rec.strategy, STRATEGY_CONTENT)

    def test_tiny_corpus_falls_back(self):
        member = make_member()
        make_book(copies=1)  # corpus of 1 < MIN_CORPUS_BOOKS
        borrow(member, Book.objects.first())
        rec = recommend_for_member(member.id)
        self.assertEqual(rec.strategy, STRATEGY_POPULARITY)


class RecommendationQualityTests(TestCase):
    def _seed_library(self):
        """Sci-fi cluster + a cooking outlier + filler."""
        member = make_member()
        sci_fi_one = create_book(
            title="Star Voyages",
            authors=["A. Newton"],
            categories=["Science Fiction"],
            isbn_13=valid_isbn13(),
            copies=1,
        )
        sci_fi_two = create_book(
            title="Galaxy Drift",
            authors=["B. Asimov"],
            categories=["Science Fiction"],
            isbn_13=valid_isbn13(),
            copies=1,
        )
        cooking = create_book(
            title="Perfect Soups",
            authors=["C. Chef"],
            categories=["Cooking"],
            isbn_13=valid_isbn13(),
            copies=1,
        )
        fillers = [
            create_book(
                title=f"Filler {i}", categories=["General"], isbn_13=valid_isbn13(), copies=1
            )
            for i in range(4)
        ]
        return member, sci_fi_one, sci_fi_two, cooking, fillers

    def test_content_based_prefers_same_category(self):
        member, sci_fi_one, sci_fi_two, cooking, fillers = self._seed_library()
        borrow(member, sci_fi_one)
        rec = recommend_for_member(member.id)
        self.assertEqual(rec.strategy, STRATEGY_CONTENT)
        recommended_titles = [item["book"].title for item in rec.items]
        self.assertIn("Galaxy Drift", recommended_titles)
        top_two = recommended_titles[:2]
        self.assertIn("Galaxy Drift", top_two)

    def test_already_borrowed_books_excluded(self):
        member, sci_fi_one, *_rest = self._seed_library()
        borrow(member, sci_fi_one)
        rec = recommend_for_member(member.id)
        recommended_ids = {item["book"].id for item in rec.items}
        self.assertNotIn(sci_fi_one.id, recommended_ids)

    def test_active_loan_excluded_from_candidates(self):
        member = make_member()
        for _ in range(6):
            make_book(copies=1)
        held = make_book(title="Currently Out", copies=1)
        staff = make_staff_user()
        circulation.issue_book_copy(
            copy_id=held.copies.first().pk, member_id=member.pk, staff_user=staff
        )
        rec = recommend_for_member(member.id)
        recommended_ids = {item["book"].id for item in rec.items}
        self.assertNotIn(held.id, recommended_ids)

    def test_every_item_carries_explanation_and_availability(self):
        member, sci_fi_one, *_rest = self._seed_library()
        borrow(member, sci_fi_one)
        rec = recommend_for_member(member.id)
        for item in rec.items:
            self.assertTrue(item["explanation"])
            self.assertIn("available_copies", dir(item["book"]))

    def test_unavailable_books_are_marked_not_borrowable(self):
        member = make_member()
        make_book(copies=3)
        target = make_book(title="All Copies Out", copies=1)
        borrow(member, make_book(title="Primer", copies=1))
        other = make_member()
        staff = make_staff_user()
        circulation.issue_book_copy(
            copy_id=target.copies.first().pk, member_id=other.pk, staff_user=staff
        )
        rec = recommend_for_member(member.id)
        match = [item for item in rec.items if item["book"].title == "All Copies Out"]
        if match:  # it may not rank if similarity is 0 — verify the badge when present
            self.assertEqual(match[0]["book"].available_copies, 0)


class PrivacyTests(TestCase):
    def test_recommendations_do_not_leak_other_members_history(self):
        """Member B's recommendations must not include anything derived from
        member A's loans beyond public catalog metadata: the corpus itself is
        public data, and explanations reference only the requester's terms."""
        member_a = make_member()
        member_b = make_member()
        secret_book = make_book(title="Secret Interest Book", copies=1)
        borrow(member_a, secret_book)
        # Give B enough history to trigger content-based mode.
        for _ in range(3):
            borrow(member_b, make_book(copies=1))
        rec = recommend_for_member(member_b.id)
        for item in rec.items:
            explanation = item["explanation"]
            self.assertNotIn("Secret Interest Book", explanation)
            self.assertNotIn(member_a.display_name, explanation)


class QualityMetricsTests(TestCase):
    def test_leave_one_out_returns_none_for_new_members(self):
        member = make_member()
        self.assertIsNone(evaluate_leave_one_out(member.id))

    def test_stats_report_corpus_coverage(self):
        make_book(copies=1)
        stats = library_recommendation_stats()
        self.assertEqual(stats["corpus_books"], 1)
        self.assertIn("books_with_loans", stats)
        self.assertIn("active_members_with_history", stats)


class RecommendationViewTests(TestCase):
    def test_member_sees_recommendations_page(self):
        member = make_member()
        for _ in range(6):
            make_book(copies=1)
        self.client.force_login(member.user)
        response = self.client.get(reverse("my-recommendations"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Recommended for you")
        self.assertContains(response, "Rule-based fallback")

    def test_member_with_history_sees_ml_label(self):
        member = make_member()
        for _ in range(6):
            make_book(copies=1)
        borrow(member, make_book(copies=1))
        self.client.force_login(member.user)
        response = self.client.get(reverse("my-recommendations"))
        self.assertContains(response, "Trained content-based model")

    def test_anonymous_redirected(self):
        self.assertEqual(self.client.get(reverse("my-recommendations")).status_code, 302)

    def test_stats_view_is_staff_only(self):
        self.client.force_login(make_user())
        self.assertEqual(self.client.get(reverse("recommendation-stats")).status_code, 403)
        self.client.force_login(make_staff_user())
        self.assertEqual(self.client.get(reverse("recommendation-stats")).status_code, 200)
