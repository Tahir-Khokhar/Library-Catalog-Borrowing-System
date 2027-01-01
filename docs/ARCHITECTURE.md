# Architecture & Design Decisions

This document records the non-obvious engineering decisions, transaction
boundaries, and the security model of the Library Catalog & Borrowing System.

## 1. Stack and shape

- **Django 5.2 LTS** on Python 3.12, server-rendered templates + forms.
- **SQLite is the only supported database backend** (explicit project
  decision): deployment = one application instance over one persistent
  database file with a backup discipline instead of DB-server tooling.
- Six domain apps + a framework-neutral `core` package (domain exceptions,
  log-hygiene helpers). No empty apps, no REST layer, no client framework.
- Dependencies: `Django==5.2.20`, `python-dotenv==1.2.1` (runtime);
  `coverage` (dev only). Deliberately minimal.

## 2. User model choice

Stock `django.contrib.auth` `User` + `MemberProfile` (OneToOne). A custom
user model was evaluated and rejected: no credential customization is needed
(authentication stays stock), and the profile carries all library-specific
state. Switching `AUTH_USER_MODEL` later would be painful — this decision is
therefore documented before the first migration, which is the point of no
return.

**Library card numbers** are generated from a 31-character unambiguous
alphabet (no `0/O/1/I`), 10 characters, `secrets.choice` — ≈ 8×10¹⁴ space,
non-guessable, with the database unique constraint as the real guarantee.

**Membership states**: `active`/`suspended` are stored; `expired` is
*derived* from `membership_expires_on < today`. Deriving avoids a scheduled
job flipping statuses and keeps "expired today" correct without cron.

## 3. Inventory model

`Book` (title) and `BookCopy` (physical item) are separate entities; all
circulation targets copies. Copy states: `available`, `on_loan`, `reserved`,
`lost`, `maintenance`, `withdrawn`.

- **Availability is always derived from copy states** — no denormalized
  counter participates in any decision.
- `Book.borrow_count` is the single denormalized statistic; it is
  non-authoritative, maintained with `F("borrow_count") + 1`, and never read
  by business logic. It exists to demonstrate atomic aggregate updates.
- Staff cannot hand-set circulation states (`available/on_loan/reserved`) —
  those change only through services, which is what keeps the model coherent.

## 4. Database-enforced invariants

| Invariant | Mechanism |
|---|---|
| ≤1 active loan per copy | `UniqueConstraint(copy, condition=returned_at IS NULL)` |
| Return time ≥ issue time | `CheckConstraint(returned_at IS NULL OR returned_at >= issued_at)` |
| ≤1 active reservation per (book, member) | `UniqueConstraint(book, member, condition=status IN (waiting, ready))` |
| READY reservations carry a pickup window | `CheckConstraint` |
| Money amounts > 0 | `CheckConstraint` on Fine/Payment/Policy fields |
| Reversal rows must reference a payment | `CheckConstraint(is_reversal ⇒ reverses IS NOT NULL)` and inverse |
| Exactly one active policy | `UniqueConstraint(is_active, condition=is_active)` |
| Copy state ∈ enum / copy number 1–999 | `CheckConstraint`s |
| ISBN uniqueness (when present) | `unique=True` on nullable `isbn_10`/`isbn_13` (multiple NULLs allowed) |

ISBN *format/checksum* is validated at service/form boundaries with pure
functions (`apps/catalog/isbn.py`) — SQLite CHECK constraints cannot express
the checksum logic portably, and the unique constraint covers the collision
risk. `validate_book_isbns` additionally rejects a mismatched ISBN-10/13 pair
and the service layer **derives the missing counterpart** (978-prefix rules
per the ISBN standard).

## 5. Service layer and transaction boundaries

Every multi-row workflow is a service function; views/forms/admin/commands
are thin wrappers. `ServiceError` carries user-safe messages; any unexpected
exception is a bug and propagates (no broad exception swallowing).

### `issue_book_copy(copy, member, staff)` — one transaction
1. The member row is write-locked FIRST via a value-neutral
   `UPDATE ... SET updated_at = updated_at` (`core.db_locks.lock_row`), then
   `select_for_update()` re-reads it. On SQLite this makes the transaction
   the writer immediately: competitors queue on the busy timeout and re-read
   fresh state, instead of deadlocking on the shared→reserved upgrade.
2. Eligibility: active user, membership active/not expired.
3. Copy state: available, or *reserved for this member* (reservation
   fulfilled in the same transaction).
4. Active-loan count < `policy.max_active_loans`.
5. Due date defaulting to policy; bounded to [today, today+180].
6. `Loan.create` — the conditional unique constraint is the concurrency
   backstop (IntegrityError → friendly "already on loan").
7. Copy → `on_loan`; `borrow_count` incremented with `F()`.

### `return_book_copy(loan, staff)` — one transaction
1. Lock the loan; reject double returns (also DB-guarded: a returned loan no
   longer matches the "active" uniqueness window).
2. Overdue fine assessment **inside** the transaction (finance service).
3. `_allocate_freed_copy`: oldest WAITING reservation (`created_at, id` FIFO)
   → becomes READY with pickup deadline `now + policy.reservation_hold_days`,
   copy → `reserved`; otherwise copy → `available`. The copy never floats
   unowned between states.

### Reservation expiry — `expire_ready_reservations(now)`
Deterministic command (and staff button). READY rows past deadline → EXPIRED;
held copies re-allocated to the next WAITING reservation or released.
Idempotent; `now` is injectable for tests.

### Payments — `record_fine_payment(...)` — one transaction
1. Idempotency: unique `submission_token` (UUID from the form). A replay
   returns the original payment (`created=False`) instead of charging again.
2. Lock the fine row (write-lock-first) → concurrent payments are
   serialised and the loser re-reads the fresh outstanding balance.
3. Amount must be > 0 and ≤ outstanding; outstanding is **derived from the
   ledger** (`Σ payments − Σ reversals`), never a mutable counter.
4. Append `Payment`; recompute fine status (outstanding / partially_paid / paid).

### Ledger corrections
Payments are immutable audit rows. Corrections append a reversal row
(`is_reversal=True, reverses=<payment>`) with a mandatory reason. Fines can
be voided only while unpaid (fines with payments require reversals first).
Admin enforces the same rules (payments read-only; fines not deletable).

### Fine assessment semantics
`assess_fine_for_loan` charges `max(0, overdue_days − grace_days) × rate`.
First assessment freezes the record; later assessments may only *increase*
the amount and only while no payments exist — payment history is never
retroactively invalidated. Batch entry point: `assess_overdue_fines` command.

## 6. CSV import pipeline

`parse_and_validate` (pure) → `run_preview` (stores batch + report) →
`run_commit`. Rules: UTF-8 only (BOM tolerated), 2 MiB / 1000 rows,
strict header list, per-row errors with row numbers, in-file duplicate ISBN
detection. Commit re-validates the stored text, then writes all valid rows in
one transaction; update rows never wipe blank fields; failure rolls back
everything and persists a FAILED marker **outside** the rolled-back
transaction (that marker was a real bug caught by tests: a status write
inside the atomic was silently erased by the rollback).

## 7. Notifications

`NotificationLog` is the idempotency marker *and* the delivery history. Rows
are scoped to a loan or a reservation with partial-unique constraints per
(scope, kind) — seven kinds exist (due notice, due reminder, overdue notice,
reservation-ready, pickup-deadline reminder, renewal confirmation, fine
notice) — so no notification is ever delivered twice, across replays or
concurrent sweeps.

Delivery lifecycle: `pending → sent | failed → (retries) → sent | abandoned`.
`_deliver()` records attempts and a **sanitised** last error (emails masked
by regex before storage; log lines use `logger.error` with the masked
message rather than `logger.exception`, because SMTP tracebacks can embed
recipient addresses). Workflow hooks (reservation-ready allocation, renewal,
first fine assessment) schedule sends via `transaction.on_commit` so nothing
is emailed before the triggering transaction is durable. Scheduled sweeps
(due reminders, overdue notices, deadline reminders, retries of
pending/failed rows) run through the cron-friendly `send_notifications`
command and are bounded by `NOTIFICATION_SWEEP_BATCH_LIMIT`.

## 8. Security model

- **AuthN**: stock Django auth; passwords only through Django hashers.
- **AuthZ**: staff pages behind `StaffRequiredMixin` (`is_staff`) and
  `PermissionRequiredMixin` (`catalog.add_book`/`change_book`). Model
  permissions are provisioned to the **Librarians** group on every
  `post_migrate`. Members reach self-service pages only.
- **IDOR**: every "my …" page derives objects from `request.user`
  (`profile_for_user`), never from URL parameters; services re-check
  ownership (`cancel_reservation` returns NotFound for foreign objects —
  existence is not confirmed to non-owners).
- **CSRF**: Django middleware on all POSTs; templates use `{% csrf_token %}`.
- **XSS**: template auto-escaping everywhere; no `|safe` on user data.
- **SQL injection**: ORM only; no `raw()` usage.
- **Mutations are POST-only** (archive, return, reserve, cancel, pay, void,
  reverse, commit) — GETs never change state.
- **Uploads**: CSV import validates extension/size at the form layer and
  encoding/content in the service; content is never executed, and the raw
  text is stored for deterministic re-validation.
- **Secrets**: env-driven settings; `DEBUG=false` without `DJANGO_SECRET_KEY`
  refuses to boot; `.env` is gitignored; dev fallback key exists only while
  `DEBUG=true`.
- **Error surfaces**: custom 403/404/500 templates; no stack traces to users;
  logs carry no PII or secrets.
- **Security headers** when `DEBUG=false`: HSTS(+preload), SSL redirect,
  secure cookies, nosniff, DENY framing, same-origin referrer.

## 9. Concurrency on SQLite (the only supported backend)

Three mechanisms work together:

1. **Write-lock-first** (`core.db_locks.lock_row`): the first statement of a
   circulation/finance transaction is a value-neutral UPDATE on the contested
   row (member, loan, fine). This removes the SQLite shared→reserved upgrade
   deadlock, in which a reader-writer would fail immediately with
   ``OperationalError: database table is locked``. Competing transactions
   queue on the busy timeout (`DJANGO_DB_TIMEOUT_SECONDS`, default 20 s) and
   proceed with fresh reads.
2. **Bounded retry** (`core.db_locks.retry_on_sqlite_lock`, 3 attempts): any
   residual lock error re-runs the whole service after rollback so it lands
   on the normal business-rule error path ("already on loan", "exceeds the
   outstanding balance") — never a raw database error.
3. **Database constraints as backstops**: conditional unique constraints
   (one active loan per copy, one active reservation per book+member), the
   reversal-consistency check, and unique submission tokens hold regardless
   of scheduling.

Threaded regression tests (`apps/circulation/tests/test_sqlite_concurrency.py`)
prove the resulting properties with real overlapping transactions: a copy
cannot take two active loans, the loan limit cannot be exceeded by racing
issues, a loan cannot be returned twice concurrently, parallel payments
cannot jointly overpay, duplicate tokens collapse to one payment, and one
member cannot hold two active reservations for a title.

Honest limits: these guarantees are specific to a single SQLite file with a
single application instance. Read-read concurrency is fine; write throughput
is serialised. This is a deliberate trade-off for a small-library deployment
and is NOT a portable multi-backend design.

## 10. Feature architecture (2026 enhancement set)

### Barcode / QR
Copy barcodes are generated at copy creation (`secrets` over a 31-char
unambiguous alphabet). QR PNGs are rendered on demand by `apps/catalog/qr.py`
(cached per payload) and encode the barcode string **only** — no member data,
no URLs — so a publicly readable code exposes nothing beyond the printed
label. The scan desk routes by copy *state* (available → issue, on-loan →
return, held → pickup notice, lost/maintenance/withdrawn → informational).
Camera scanning uses the browser's built-in `BarcodeDetector` where present;
the manual barcode form is the universal fallback and requires no JS.

### Loan renewals
`circulation.services.renew_loan` is the single policy enforcement point:
active loans only, not overdue, member eligible, `renewals_count <
LibraryPolicy.max_renewals`, no outstanding fine, no waiting/ready
reservation on the title; due date extends from `max(today, due_on)` by
`loan_days` under the same 180-day cap. The loan row is write-locked first
(same SQLite contention pattern as returns).

### Analytics
`apps/analytics/services.build_report` computes every figure from database
aggregations (Count/Sum/TruncMonth) — no counters, no hardcoded stats. Charts
are server-rendered SVG strings (`charts.svg_bar_chart`) with explicit
empty-state handling; exports are CSV (stdlib) and PDF (ReportLab), both
staff-only and date-range filtered.

### Recommendations
`apps/recommendations/services` trains scikit-learn TF-IDF vectors over book
metadata corpora and scores cosine similarity against a member-profile vector
built exclusively from *that member's* borrowing history (titles, summaries,
categories, authors). Results are always labelled with their strategy —
`content_based_tfidf` (trained ML) vs `popularity_fallback` (rule-based, used
for cold start / sparse data) — and every item explains *why*. Leave-one-out
hit-rate (`evaluate_leave_one_out`) is exposed for staff where history is
sufficient. `np.matrix` → `np.asarray` conversion is required for sklearn ≥1.8
cosine similarity on sparse means (a real bug caught during development).

### Scheduled notifications
See section 7. The sweep orchestrator (`run_notification_sweep`) is
idempotent and cheap by design — cron every few minutes is safe. Retries are
bounded by `NOTIFICATION_MAX_ATTEMPTS`; exhausted rows become `abandoned`
(kept as history, never re-attempted).

### Audit trail (apps/audit)
`record_audit(action=..., actor=..., obj=..., detail=...)` is the single
write path; it is best-effort (an audit failure never breaks the operation it
observes). `AuditLog` stores actor, dotted action slug, object type/id/repr
and a sanitised JSON detail (≤20 keys, values stringified and capped).
Append-only enforcement: `default_permissions = ("view",)` means add/change/
delete permissions are never created, and the Admin registration is strictly
read-only. Failed logins are captured via the `user_login_failed` signal
(username only). Staff browse at `/audit/` with action-prefix, object-type,
actor and date filters.

### AI integration (apps/assistant + catalog enrichment)
The GLM client (`apps/assistant/glm.py`) is stdlib-only (`urllib`): Bearer
auth against `ZAI_API_BASE/chat/completions`, 2 MiB response cap, typed
errors (`NotConfigured` / `Unavailable` / `Rejected`). `tools.py` is the only
database bridge: read-only lookups whose member-scoped functions take the
authenticated member's profile and filter by it — horizontal access to
another member's data has no code path. The orchestration service rate-limits
per user via the cache, caps message size, bounds session history, and builds
the prompt from tool output only. AI output is untrusted display text.

Catalog enrichment (`apps/catalog/ai_enrichment.py`) requests strict JSON,
strips code fences defensively, validates/caps every field and whitelists
difficulty levels; suggestions are advisory JSON to the book form and never
write to `Book` directly — only the librarian's subsequent (audited) save of
the standard form changes data.

### Natural-language search (apps/catalog/nl_search.py)
A deterministic parser turns ordinary queries into structured filters
(year windows from "after/before/in YYYY", availability phrases, trailing
"by Author" capture, stopword removal). The view applies these as real ORM
filters on live books; ISBN-shaped queries bypass interpretation for exact
matching. The results page states the interpretation. Deliberate decision:
catalog search never depends on an external AI service; conversational
discovery lives in the assistant, which is likewise grounded in tool data.

236 tests across: ISBN checksums/conversions; Open Library success/no-result/
malformed/timeout/429/cache-hit (all network mocked); registration & card
uniqueness; membership states incl. derived expiry; issue/return happy paths
and every rejection (unavailable copy, suspended/expired member, loan limit,
duplicate issue, double return); month/year/leap-day date boundaries; grace
period and rate configuration; partial/full payment, overpayment/negative
rejection, token-replay idempotency, reversal ledger integrity, protected
deletes; reservation FIFO incl. same-timestamp tie-breaker, allocation on
return, fulfilment on issue, expiry re-allocation chains, cancellation rules;
CSV validation/encodings/limits/preview/atomic commit/rollback; notification
on-commit timing, idempotency, raw-signal guard, failure handling, PII-free
logs; view-level permission and IDOR denial for every role boundary;
threaded SQLite concurrency tests (competing issues/returns/payments/
reservations); backup and restore-verification commands.
