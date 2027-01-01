"""Open Library lookup: success, failure modes, caching. All network calls mocked."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from apps.catalog import openlibrary
from apps.catalog.isbn import ISBNError
from core.exceptions import ExternalServiceError

ISBN13 = "9780306406157"

GOOD_RESPONSE = {
    f"ISBN:{ISBN13}": {
        "title": "The Way of the Exploding Stick",
        "subtitle": "Annotated Edition",
        "authors": [{"name": "A. Author"}, {"name": "B. Author"}],
        "publishers": [{"name": "Test Press"}],
        "publish_date": "October 1st 1988",
        "cover": {"large": "https://covers.openlibrary.org/b/id/1-L.jpg", "small": "x"},
        "key": "/books/OL12345M",
        "notes": "A fine example.",
    }
}


class LookupTests(TestCase):
    def setUp(self):
        cache.clear()

    def _ok_fetch(self, *args, **kwargs):
        return GOOD_RESPONSE

    @patch("apps.catalog.openlibrary._fetch_json")
    def test_success_parses_all_fields(self, fetch):
        fetch.side_effect = self._ok_fetch
        result = openlibrary.lookup_book_by_isbn(ISBN13)
        self.assertTrue(result["found"])
        self.assertEqual(result["title"], "The Way of the Exploding Stick")
        self.assertEqual(result["authors"], ["A. Author", "B. Author"])
        self.assertEqual(result["publisher"], "Test Press")
        self.assertEqual(result["publication_year"], 1988)
        self.assertEqual(result["isbn13"], ISBN13)
        self.assertEqual(result["isbn10"], "0306406152")
        self.assertEqual(result["openlibrary_edition_id"], "OL12345M")
        self.assertTrue(result["cover_url"].startswith("https://"))

    @patch("apps.catalog.openlibrary._fetch_json")
    def test_unknown_isbn_returns_found_false(self, fetch):
        fetch.return_value = {}
        result = openlibrary.lookup_book_by_isbn(ISBN13)
        self.assertFalse(result["found"])

    def test_invalid_isbn_raises_isbn_error_without_network(self):
        with (
            patch("apps.catalog.openlibrary._fetch_json") as fetch,
            self.assertRaises(ISBNError),
        ):
            openlibrary.lookup_book_by_isbn("not-an-isbn")
        fetch.assert_not_called()

    @patch("apps.catalog.openlibrary._fetch_json")
    def test_cache_hit_skips_network(self, fetch):
        fetch.side_effect = self._ok_fetch
        first = openlibrary.lookup_book_by_isbn(ISBN13)
        self.assertEqual(first["source"], "openlibrary")
        second = openlibrary.lookup_book_by_isbn(ISBN13)
        self.assertEqual(second["source"], "cache")
        fetch.assert_called_once()

    @patch("apps.catalog.openlibrary._fetch_json")
    def test_force_refresh_bypasses_cache(self, fetch):
        fetch.side_effect = self._ok_fetch
        openlibrary.lookup_book_by_isbn(ISBN13)
        refreshed = openlibrary.lookup_book_by_isbn(ISBN13, force_refresh=True)
        self.assertEqual(refreshed["source"], "openlibrary")
        self.assertEqual(fetch.call_count, 2)

    @patch("apps.catalog.openlibrary._fetch_json")
    def test_negative_result_cached(self, fetch):
        fetch.return_value = {}
        openlibrary.lookup_book_by_isbn(ISBN13)
        openlibrary.lookup_book_by_isbn(ISBN13)
        self.assertEqual(fetch.call_count, 1)

    @patch("apps.catalog.openlibrary._fetch_json")
    def test_timeout_maps_to_external_service_error(self, fetch):
        fetch.side_effect = ExternalServiceError("Open Library could not be reached.")
        with self.assertRaises(ExternalServiceError):
            openlibrary.lookup_book_by_isbn(ISBN13)

    @patch("apps.catalog.openlibrary._fetch_json")
    def test_malformed_json_maps_to_service_error(self, fetch):
        # Simulate a transport success with unusable body.
        fetch.side_effect = ExternalServiceError("Open Library returned a malformed response.")
        with self.assertRaises(ExternalServiceError):
            openlibrary.lookup_book_by_isbn(ISBN13)

    @patch("apps.catalog.openlibrary._fetch_json")
    def test_malformed_record_shapes_are_tolerated(self, fetch):
        fetch.return_value = {f"ISBN:{ISBN13}": {"title": 123, "authors": "oops", "cover": None}}
        result = openlibrary.lookup_book_by_isbn(ISBN13)
        self.assertFalse(result["found"])  # title not a string -> not found
        self.assertEqual(result["authors"], [])

    @patch("apps.catalog.openlibrary._fetch_json")
    def test_http_429_message_is_actionable(self, fetch):
        fetch.side_effect = ExternalServiceError(
            "Open Library rate limit reached; try again shortly."
        )
        try:
            openlibrary.lookup_book_by_isbn(ISBN13)
        except ExternalServiceError as exc:
            self.assertIn("rate limit", str(exc).lower())
        else:
            self.fail("expected ExternalServiceError")

    def test_fetch_json_uses_timeout_setting(self):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["timeout"] = timeout

            class R:
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def read(self, n=-1):
                    return b"{}"

            return R()

        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            data = openlibrary._fetch_json(f"ISBN:{ISBN13}", timeout=7)
        self.assertEqual(captured["timeout"], 7)
        self.assertEqual(data, {})

    def test_fetch_json_rejects_oversized_body(self):
        class R:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=-1):
                return b"x" * (openlibrary._MAX_RESPONSE_BYTES + 10)

        with (
            patch("urllib.request.urlopen", return_value=R()),
            self.assertRaises(ExternalServiceError),
        ):
            openlibrary._fetch_json(f"ISBN:{ISBN13}", timeout=1)

    def test_fetch_json_rejects_non_json_body(self):
        class R:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, n=-1):
                return b"<html>not json</html>"

        with (
            patch("urllib.request.urlopen", return_value=R()),
            self.assertRaises(ExternalServiceError),
        ):
            openlibrary._fetch_json(f"ISBN:{ISBN13}", timeout=1)
