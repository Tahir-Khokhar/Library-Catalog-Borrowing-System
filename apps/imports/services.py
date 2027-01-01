"""CSV bulk book import: strict validation, dry-run preview, atomic commit.

Column spec (header row required, case-insensitive):
    title,isbn,author,publisher,category,publication_year,copies

* ``title`` required; ``isbn`` optional (ISBN-10 or ISBN-13, checksum-validated).
* ``author``/``category`` accept semicolon-separated lists.
* ``publication_year`` optional integer 1400-2100; ``copies`` optional 0-50
  (only used when creating a new book).
* Encoding must be UTF-8 (BOM tolerated). Size/row limits enforced.
* On update rows, blank optional fields leave existing data untouched.
"""

from __future__ import annotations

import csv
import io
import logging

from django.conf import settings
from django.db import transaction

from apps.audit.services import IMPORT_COMMITTED, record_audit
from apps.catalog import services as catalog_services
from apps.catalog.isbn import ISBNError
from apps.catalog.isbn import normalize as normalize_isbn
from apps.catalog.isbn import parse as parse_isbn
from apps.imports.models import ImportBatch
from core.exceptions import ServiceError

logger = logging.getLogger("library.imports")

EXPECTED_HEADERS = [
    "title",
    "isbn",
    "author",
    "publisher",
    "category",
    "publication_year",
    "copies",
]
MAX_TITLE_LENGTH = 200
MAX_NAME_LENGTH = 200
MAX_CATEGORY_LENGTH = 100
MAX_COPIES_PER_ROW = 50
YEAR_MIN, YEAR_MAX = 1400, 2100


def _decode_upload(uploaded_file) -> str:
    max_bytes = settings.IMPORT_MAX_FILE_BYTES
    data = uploaded_file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ServiceError(f"File is too large (limit {max_bytes // 1024} KiB).", code="file_size")
    if not data:
        raise ServiceError("The uploaded file is empty.", code="empty")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ServiceError(
            "File must be UTF-8 encoded (with or without BOM).", code="encoding"
        ) from exc
    if "\x00" in text:
        raise ServiceError("File appears to be binary; a UTF-8 CSV is required.", code="encoding")
    return text


def _parse_year(value: str) -> int | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        year = int(value)
    except ValueError as exc:
        raise ValueError(f"publication_year {value!r} is not a number") from exc
    if year < YEAR_MIN or year > YEAR_MAX:
        raise ValueError(f"publication_year must be between {YEAR_MIN} and {YEAR_MAX}")
    return year


def _parse_copies(value: str) -> int:
    value = (value or "").strip()
    if not value:
        return 0
    try:
        copies = int(value)
    except ValueError as exc:
        raise ValueError(f"copies {value!r} is not a number") from exc
    if copies < 0 or copies > MAX_COPIES_PER_ROW:
        raise ValueError(f"copies must be between 0 and {MAX_COPIES_PER_ROW}")
    return copies


def parse_and_validate(text: str) -> dict:
    """Validate the whole CSV; return rows plus row-level errors.

    Raises ServiceError only for *fatal* problems (headers, encoding already
    handled, row count); individual bad rows are reported in ``row_errors`` so
    the dry-run preview can show exactly what to fix.
    """
    reader = csv.reader(io.StringIO(text))
    rows = list(reader)

    if not rows or not any(cell.strip() for cell in rows[0]):
        raise ServiceError("The CSV file is empty or has no header row.", code="empty")

    header = [cell.strip().lower() for cell in rows[0]]
    missing = [h for h in EXPECTED_HEADERS if h not in header]
    if missing:
        raise ServiceError(
            "Missing required column(s): " + ", ".join(missing) + ". "
            f"Expected header: {','.join(EXPECTED_HEADERS)}",
            code="headers",
        )

    max_rows = settings.IMPORT_MAX_ROWS
    data_rows = rows[1:]
    if len(data_rows) > max_rows:
        raise ServiceError(f"The file contains more than {max_rows} data rows.", code="rows")

    idx = {name: header.index(name) for name in EXPECTED_HEADERS}
    parsed_rows: list[dict] = []
    row_errors: list[dict] = []
    skipped = 0
    seen_isbns: set[str] = set()

    for line_no, raw in enumerate(data_rows, start=2):
        if not raw or not any(value.strip() for value in raw):
            skipped += 1
            continue
        row, errors = _parse_row(raw, idx, line_no, seen_isbns)
        if errors:
            row_errors.append({"row": line_no, "errors": errors})
        else:
            parsed_rows.append(row)

    return {
        "rows": parsed_rows,
        "row_errors": row_errors,
        "skipped_rows": skipped,
        "total_data_rows": len(data_rows),
    }


def _split_semis(value: str) -> list[str]:
    return [part.strip() for part in (value or "").split(";") if part.strip()]


def _parse_row(
    raw: list[str], idx: dict[str, int], line_no: int, seen_isbns: set[str]
) -> tuple[dict, list[str]]:
    """Validate one CSV data row.

    Returns ``(row, errors)`` — a row with a non-empty ``errors`` list must
    not be imported. ``seen_isbns`` is mutated to track in-file duplicates.
    Extracted from the loop so the cell accessor binds its arguments
    explicitly (no late-binding closures over loop variables).
    """

    def cell(name: str) -> str:
        position = idx[name]
        return raw[position].strip() if position < len(raw) else ""

    errors: list[str] = []
    row: dict = {"row": line_no}

    title = cell("title")[:MAX_TITLE_LENGTH]
    if not title:
        errors.append("title is required")
    row["title"] = title

    isbn_10 = isbn_13 = None
    raw_isbn = normalize_isbn(cell("isbn"))
    if raw_isbn:
        try:
            pair = parse_isbn(raw_isbn)
            isbn_10, isbn_13 = pair["isbn10"], pair["isbn13"]
            if isbn_13 in seen_isbns:
                errors.append(f"duplicate ISBN {raw_isbn} within this file")
            else:
                seen_isbns.add(isbn_13)
        except ISBNError as exc:
            errors.append(str(exc))
    row["isbn_10"], row["isbn_13"] = isbn_10, isbn_13

    row["authors"] = [name[:MAX_NAME_LENGTH] for name in _split_semis(cell("author"))]
    row["publisher"] = cell("publisher")[:MAX_NAME_LENGTH] or None
    row["categories"] = [name[:MAX_CATEGORY_LENGTH] for name in _split_semis(cell("category"))]

    try:
        row["publication_year"] = _parse_year(cell("publication_year"))
    except ValueError as exc:
        row["publication_year"] = None
        errors.append(str(exc))
    try:
        row["copies"] = _parse_copies(cell("copies"))
    except ValueError as exc:
        row["copies"] = 0
        errors.append(str(exc))

    return row, errors


@transaction.atomic
def run_preview(*, uploaded_file, staff_user) -> ImportBatch:
    """Decode, validate and store a dry-run batch. Writes nothing to catalog."""
    text = _decode_upload(uploaded_file)
    report = parse_and_validate(text)
    filename = (getattr(uploaded_file, "name", "") or "upload.csv")[:255]
    batch = ImportBatch.objects.create(
        filename=filename,
        file_size=len(text.encode("utf-8")),
        mode=ImportBatch.Mode.PREVIEW,
        status=ImportBatch.Status.PREVIEWED,
        raw_text=text,
        summary=report,
        created_by=staff_user,
    )
    logger.info("Import preview #%s: %s rows validated.", batch.pk, len(report["rows"]))
    return batch


def _mark_failed(batch: ImportBatch, message: str) -> None:
    """Persist a FAILED marker in its own transaction (outside any rollback)."""
    batch.status = ImportBatch.Status.FAILED
    batch.error_message = message[:2000]
    batch.save(update_fields=["status", "error_message", "updated_at"])


def run_commit(*, batch_id: int, staff_user) -> ImportBatch:
    """Commit a previewed batch. All-or-nothing per batch (single transaction).

    Rows that failed validation are never imported; the rest are created or
    updated. Any unexpected database failure rolls the whole batch back AND
    leaves a durable FAILED marker on the batch (written outside the rolled-
    back transaction).
    """
    # Re-validate the stored content first (autocommit — no writes yet).
    batch = ImportBatch.objects.get(pk=batch_id)
    if batch.status == ImportBatch.Status.COMMITTED:
        raise ServiceError("This batch has already been committed.", code="already_committed")
    try:
        report = parse_and_validate(batch.raw_text)
    except ServiceError as exc:
        _mark_failed(batch, str(exc))
        raise

    try:
        with transaction.atomic():
            batch = ImportBatch.objects.select_for_update().get(pk=batch_id)
            if batch.status == ImportBatch.Status.COMMITTED:
                raise ServiceError(
                    "This batch has already been committed.", code="already_committed"
                )

            created = updated = 0
            for row in report["rows"]:
                book = catalog_services.find_book_by_isbn(row["isbn_10"], row["isbn_13"])
                if book is None:
                    catalog_services.create_book(
                        title=row["title"],
                        authors=row["authors"],
                        publisher=row["publisher"],
                        categories=row["categories"],
                        publication_year=row["publication_year"],
                        isbn_10=row["isbn_10"],
                        isbn_13=row["isbn_13"],
                        copies=row["copies"],
                    )
                    created += 1
                else:
                    catalog_services.update_book(
                        book,
                        title=row["title"],
                        authors=row["authors"] or None,
                        publisher=row["publisher"],
                        categories=row["categories"] or None,
                        publication_year=row["publication_year"],
                    )
                    updated += 1

            batch.mode = ImportBatch.Mode.COMMIT
            batch.status = ImportBatch.Status.COMMITTED
            batch.summary = {**report, "created": created, "updated": updated}
            batch.save()
    except ServiceError:
        raise  # already-marked or caller-visible; nothing new to persist here
    except Exception as exc:
        _mark_failed(batch, f"Commit failed and was rolled back: {type(exc).__name__}")
        raise ServiceError(
            "The import failed and nothing was written; the batch is marked as failed."
        ) from exc

    logger.info(
        "Import batch #%s committed: %s created, %s updated, %s failed rows.",
        batch.pk,
        created,
        updated,
        len(report["row_errors"]),
    )
    record_audit(
        action=IMPORT_COMMITTED,
        actor=staff_user,
        obj=batch,
        detail={
            "created": created,
            "updated": updated,
            "failed": len(report["row_errors"]),
        },
    )
    return batch
