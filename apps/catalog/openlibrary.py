"""Open Library ISBN metadata lookup.

Design rules (from the project brief):
* One bounded HTTP request per explicit staff lookup -- never during ordinary
  page rendering.
* Request timeout, response-size cap and defensive parsing.
* Results (and negative results) cached through Django's cache framework.
* Every failure mode (DNS, timeout, HTTP error, rate limit, malformed body)
  degrades gracefully: the caller gets :class:`ExternalServiceError` and can
  still add books manually.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.parse
import urllib.request

from django.conf import settings

from apps.catalog.isbn import extract_year, normalize, parse
from core.exceptions import ExternalServiceError

logger = logging.getLogger("library.catalog.openlibrary")

_API_URL = "https://openlibrary.org/api/books"
_MAX_RESPONSE_BYTES = 1_000_000  # Defensive cap on body size.


def _cache_key(isbn13: str) -> str:
    return f"openlib:isbn13:{isbn13}"


def _fetch_json(bibkey: str, timeout: int) -> dict:
    """Perform the HTTP GET and return parsed JSON, raising ExternalServiceError
    on any transport/parse problem."""
    query = urllib.parse.urlencode({"bibkeys": bibkey, "format": "json", "jscmd": "data"})
    url = f"{_API_URL}?{query}"
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "User-Agent": "LibraryCatalog/1.0"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            status = getattr(response, "status", 200)
            if status >= 400:  # pragma: no cover - urlopen raises HTTPError instead
                raise ExternalServiceError(f"Open Library returned HTTP {status}.")
            body = response.read(_MAX_RESPONSE_BYTES + 1)
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            logger.warning("Open Library rate limit hit (HTTP 429).")
            raise ExternalServiceError(
                "Open Library rate limit reached; try again shortly."
            ) from exc
        logger.warning("Open Library HTTP error: %s", exc.code)
        raise ExternalServiceError("Open Library is temporarily unavailable.") from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
        logger.warning("Open Library request failed: %s", type(exc).__name__)
        raise ExternalServiceError("Open Library could not be reached.") from exc
    except Exception as exc:  # noqa: BLE001 - transport layer is untrusted
        logger.warning("Open Library unexpected transport error: %s", type(exc).__name__)
        raise ExternalServiceError("Open Library could not be reached.") from exc

    if len(body) > _MAX_RESPONSE_BYTES:
        logger.warning("Open Library response exceeded size cap; ignoring.")
        raise ExternalServiceError("Open Library returned an unexpectedly large response.")

    try:
        data = json.loads(body.decode("utf-8", errors="strict"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("Open Library returned malformed JSON.")
        raise ExternalServiceError("Open Library returned a malformed response.") from exc

    if not isinstance(data, dict):
        logger.warning("Open Library JSON was not an object.")
        raise ExternalServiceError("Open Library returned a malformed response.")
    return data


def _extract_edition_id(record: dict) -> str:
    key = record.get("key") or ""
    if isinstance(key, str) and key.startswith("/books/"):
        return key.rsplit("/", 1)[-1][:32]
    identifiers = record.get("identifiers") or {}
    openlibrary_ids = identifiers.get("openlibrary") or []
    if openlibrary_ids and isinstance(openlibrary_ids[0], str):
        return openlibrary_ids[0][:32]
    return ""


def lookup_book_by_isbn(raw_isbn: str, *, force_refresh: bool = False) -> dict:
    """Look up a book by ISBN-10 or ISBN-13 via Open Library.

    Returns a dict::

        {"found": bool, "isbn10": ..., "isbn13": ..., "title": ..., "subtitle": ...,
         "authors": [names...], "publisher": ..., "publication_year": int|None,
         "summary": ..., "cover_url": ..., "openlibrary_edition_id": ...,
         "source": "cache" | "openlibrary"}

    Raises:
        ISBNError: the supplied value is not a syntactically valid ISBN.
        ExternalServiceError: the network/API interaction failed. Results are
            never fabricated; callers must treat lookup as best-effort.
    """
    cleaned = normalize(raw_isbn)
    pair = parse(cleaned)  # raises ISBNError for garbage input
    isbn13 = pair["isbn13"] or ""
    isbn10 = pair["isbn10"] or ""

    result: dict = {
        "found": False,
        "isbn10": isbn10 or None,
        "isbn13": isbn13 or None,
        "title": "",
        "subtitle": "",
        "authors": [],
        "publisher": "",
        "publication_year": None,
        "summary": "",
        "cover_url": "",
        "openlibrary_edition_id": "",
        "source": "openlibrary",
    }

    if not force_refresh:
        cached = cache_get(isbn13)
        if cached is not None:
            return {**cached, "source": "cache"}

    bibkey = f"ISBN:{isbn13}"
    timeout = settings.OPENLIBRARY_TIMEOUT_SECONDS
    data = _fetch_json(bibkey, timeout)

    record = data.get(bibkey)
    if not isinstance(record, dict):
        # Definitive "no such edition" -> cache the negative result briefly so
        # repeated staff attempts do not hammer the API.
        cache_set(isbn13, result, settings.OPENLIBRARY_NEGATIVE_CACHE_TTL_SECONDS)
        return result

    _apply_record(result, record)

    if result["found"]:
        cache_set(isbn13, result, settings.OPENLIBRARY_CACHE_TTL_SECONDS)
    else:
        cache_set(isbn13, result, settings.OPENLIBRARY_NEGATIVE_CACHE_TTL_SECONDS)
    return result


def _apply_record(result: dict, record: dict) -> None:
    """Shape an Open Library "data" record into ``result`` (defensively).

    The API response is untrusted: every field is type-checked and
    length-capped. Mutates ``result`` in place.
    """
    title = record.get("title")
    result["found"] = isinstance(title, str) and bool(title)
    result["title"] = title[:200] if isinstance(title, str) else ""
    subtitle = record.get("subtitle")
    result["subtitle"] = str(subtitle)[:200] if isinstance(subtitle, str) else ""

    authors = []
    for item in record.get("authors") or []:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            authors.append(item["name"][:200])
    result["authors"] = authors[:10]

    publishers = record.get("publishers") or []
    for item in publishers:
        if isinstance(item, dict) and isinstance(item.get("name"), str):
            result["publisher"] = item["name"][:200]
            break

    result["publication_year"] = extract_year(record.get("publish_date"))

    excerpt = record.get("excerpts") or []
    notes = record.get("notes")
    if excerpt and isinstance(excerpt[0], dict) and isinstance(excerpt[0].get("text"), str):
        result["summary"] = excerpt[0]["text"][:2000]
    elif isinstance(notes, str):
        result["summary"] = notes[:2000]

    cover = record.get("cover") or {}
    if isinstance(cover, dict):
        for size in ("large", "medium", "small"):
            url = cover.get(size)
            if isinstance(url, str) and url.startswith("http"):
                result["cover_url"] = url[:500]
                break

    result["openlibrary_edition_id"] = _extract_edition_id(record)


# Cache access is wrapped so tests can patch a single point and so a broken
# cache backend can never take the lookup down (failure degrades to a fetch).
def cache_get(isbn13: str):
    from django.core.cache import cache

    try:
        return cache.get(_cache_key(isbn13))
    except Exception:  # noqa: BLE001 - cache is best-effort  # pragma: no cover
        logger.warning("Cache read failed during ISBN lookup.", exc_info=True)
        return None


def cache_set(isbn13: str, result: dict, ttl: int) -> None:
    from django.core.cache import cache

    try:
        cache.set(_cache_key(isbn13), result, ttl)
    except Exception:  # noqa: BLE001 - cache is best-effort  # pragma: no cover
        logger.warning("Cache write failed during ISBN lookup.", exc_info=True)
