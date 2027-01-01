# Library Catalog & Borrowing System

A production-oriented, server-rendered Django application for running a small
library: catalog management with ISBN integrity, member accounts with library
cards, physical-copy circulation (issue/return), a FIFO reservation queue,
configurable overdue fines with an auditable payment ledger, a validated CSV
bulk import, scheduled email notifications with retries, an append-only audit
trail, barcode/QR identification, analytics, machine-learning recommendations,
and optional AI features (library assistant, natural-language search, catalog
metadata suggestions) powered by the Z.ai GLM API.

Built with **Python 3.12** and **Django 5.2 LTS** using Django Templates,
Django Forms and Django Admin. No REST framework, no frontend framework, no
microservices — deliberately.

## Features

| Area | What is implemented |
|---|---|
| **Catalog** | Books, authors, publishers, categories, physical copies; create/edit/archive/restore; search, filters, pagination; ISBN-10/13 normalisation + checksum validation + uniqueness (including cross-format duplicates); Open Library metadata lookup with timeout, caching and graceful degradation |
| **Members** | Self-service and desk-side registration, unique non-guessable card numbers (`LIB-XXXXXXXXXX`), profile management, active/suspended/expired membership states (expiry derived from a date, no cron needed) |
| **Circulation** | Issue a *specific physical copy* with due dates, enforced borrowing limits and eligibility; returns with staff attribution; overdue detection; database-enforced single-active-loan-per-copy |
| **Reservations** | FIFO queue per title (`created_at` + id tie-breaker), automatic allocation of returned copies inside the return transaction, pickup window with expiry (management command or staff button), duplicate-reservation prevention |
| **Fines & payments** | Configurable loan duration, grace period, per-day fine, currency and loan cap; fine assessment on return or in batch; partial payments supported; **append-only payment ledger** with auditable reversals (no edits/deletes); duplicate-submission protection via idempotency tokens |
| **CSV import** | Librarian-only upload → dry-run preview with row-level errors → explicit atomic commit; strict header spec, UTF-8 enforcement, size/row limits, duplicate detection; created/updated/skipped/failed summary |
| **Notifications** | Seven kinds: due-date notice on issue, upcoming due-date reminders, overdue notices, reservation-ready, pickup-deadline reminders, renewal confirmations, fine notices. Cron-friendly sweep (`send_notifications`) with per-scope idempotency, delivery status history (pending/sent/failed/abandoned), bounded retries and sanitised error recording; workflow hooks fire via `transaction.on_commit` |
| **Audit trail** | Append-only record of catalog, membership, circulation, finance, import and security events (who, what, which object, when, small sanitised detail); no add/change/delete permissions, read-only in Admin, staff browser at `/audit/` |
| **AI Library Assistant** | Optional chat assistant (`/assistant/`) grounded in live library data via permission-scoped read-only tools: catalog search, policy rules, the member's own loans/reservations/fines. Per-user hourly rate limit, bounded history, graceful "not configured"/outage states, output rendered as untrusted text. Powered by the Z.ai GLM API (see *AI features*) |
| **Natural-language search** | Ordinary-language queries ("databases published after 2015", "available python books") parsed deterministically into real database filters — year windows, availability, author capture; ISBNs keep exact matching; the results page states how the query was interpreted. No external service involved |
| **AI catalog enrichment** | Staff-only metadata suggestions (summary, keywords, categories, difficulty, related titles) on the book form — advisory only, reviewed by a librarian, never written automatically; generation is audited |
| **Admin** | Full Django Admin with search/filters, guarded actions (no fine/payment deletion; payments read-only) |
| **Barcodes & QR** | Every physical copy carries a unique non-guessable barcode with a printable QR label (single or batch sheet); member cards print with a personal QR encoding only the card number; staff scan desk routes each scan by copy state (available → issue, on loan → return) with camera support where the browser provides it and a manual lookup fallback |
| **Member dashboard** | Self-service home with loans, overdue flags, fines, reservations, notifications inbox, printable receipts, policy-driven loan renewals (limit, overdue/fine/reservation guards), and IDOR-safe ownership on every page |
| **Analytics & reports** | Staff dashboard built on real database aggregates (titles, copies, members, active/overdue loans, copy-status breakdown, monthly borrowing and membership trends, category popularity, most/least borrowed, fine collection vs outstanding) with date-range filters, server-side SVG charts (no CDN), and CSV/PDF exports |
| **Recommendations** | Content-based engine: TF-IDF over book metadata (title, summary, categories, authors) matched against the member's own borrowing profile, with per-item explanations, availability badges, and a clearly-labelled rule-based popularity fallback for cold start. No external AI APIs.

## Architecture overview

```
config/          settings (env-driven), root URLs, WSGI/ASGI, health check
apps/
  catalog/       Author, Publisher, Category, Book, BookCopy; ISBN utils;
                 Open Library client; catalog services
  members/       MemberProfile + card numbers; registration & lifecycle;
                 Librarians group provisioning
  circulation/   Loan, Reservation; issue/return/reservation services
  finance/       LibraryPolicy, Fine, Payment (ledger); assessment/payment services
  imports/       ImportBatch; CSV parse/validate/preview/commit services
  notifications/ NotificationLog (loans + reservations); email service, sweeps,
                 retry handling, workflow hooks
  audit/         append-only AuditLog + record_audit service; staff browser
  analytics/     staff dashboard, SVG charts, CSV/PDF exports
  recommendations/ TF-IDF content-based engine (scikit-learn)
  assistant/     AI Library Assistant: GLM client, scoped read-only tools,
                 rate limiting, chat views
catalog extras:  qr.py (QR rendering), nl_search.py (query interpreter),
                 ai_enrichment.py (metadata suggestions)
core/            shared domain exceptions and log-hygiene helpers (not an app)
templates/, static/   server-rendered UI (single stylesheet, no CDNs)
```

Business rules live in **service functions** (`apps/*/services.py`) — views,
forms, admin actions and management commands all call the same services, so
invariants are enforced once. Critical invariants are additionally enforced by
database constraints (conditional unique constraints, check constraints).

See `docs/ARCHITECTURE.md` for design decisions, transaction boundaries and
the concurrency model.

## Prerequisites

- Python 3.12 (Django 5.2 LTS supports 3.10–3.13)
- Git
- SQLite is the **only** supported database backend (a deliberate project
  decision — see `docs/DEPLOYMENT.md` for what that means operationally).

## Quickstart (development)

```bash
git clone <repository-url>
cd library-catalog-borrowing-system

# 1. Virtual environment
python3 -m venv .venv
source .venv/bin/activate

# 2. Dependencies (pinned)
pip install -r requirements.txt

# 3. Environment
cp .env.example .env          # development defaults work as-is

# 4. Database
python manage.py migrate      # creates db.sqlite3 (gitignored)

# 5. Admin account
python manage.py createsuperuser

# 6. Run
python manage.py runserver
```

Open <http://127.0.0.1:8000/>. Register a member account at `/accounts/register/`
or use the admin at `/admin/`.

### Granting staff access

Staff pages additionally require the **Librarians** group (provisioned with
model permissions automatically on every `migrate`). Two ways:

- In Django Admin → *Authentication and Authorization* → *Groups*: add the
  user to the pre-created **Librarians** group, or
- make the user a superuser (superusers bypass permission checks).

## Tests

```bash
python manage.py test                 # full suite (SQLite)
coverage run --source=apps,config,core manage.py test
coverage report                       # if you installed requirements-dev.txt
```

Other useful commands:

```bash
python manage.py check
python manage.py check --deploy        # with DJANGO_DEBUG=false it must be clean
python manage.py makemigrations --check --dry-run
python manage.py expire_reservations   # cron: expire stale pickup holds
python manage.py assess_overdue_fines  # cron: batch fine assessment
python manage.py send_notifications    # cron: reminders/overdue/deadlines/retries
python manage.py backup_database       # cron: consistent, verified backups
python manage.py verify_database <file>
```

New-feature quick reference:

- **Scan desk** (staff): `/circulation/scan/` — camera scanning where the browser
  supports `BarcodeDetector` (Chrome/Edge/Android over HTTPS), manual barcode
  entry everywhere else. Copy labels: book page → *Labels*; QR PNG per copy at
  `/copies/<id>/qr.png`.
- **Member dashboard**: `/my/dashboard/`; notifications `/my/notifications/`;
  receipts via the fines page; renewals via the loans page (limits enforced
  server-side).
- **Analytics** (staff): `/analytics/` with `?start=YYYY-MM-DD&end=YYYY-MM-DD`
  filters and CSV/PDF export buttons.
- **Recommendations**: `/recommendations/` — strategy is always labelled
  (trained TF-IDF vs rule-based fallback).
- **AI assistant**: `/assistant/` (login required) — ask about the catalog,
  rules, or your own loans/reservations/fines.
- **Audit trail** (staff): `/audit/` with action/object/actor/date filters.

```bash
ruff check . && ruff format --check .   # lint + format (requirements-dev.txt)
```
```

## CSV import

Staff-only (`/imports/`). Workflow: upload → automatic **dry-run preview**
with row-level errors → explicit *Commit*. The commit writes all valid rows in
one database transaction; failures roll back completely and mark the batch
FAILED.

Expected header (case-insensitive):

```
title,isbn,author,publisher,category,publication_year,copies
```

- `title` required (≤200 chars); `isbn` optional but checksum-validated
  (ISBN-10 or ISBN-13) and unique
- `author`/`category`: semicolon-separated lists
- `publication_year`: 1400–2100; `copies`: 0–50 (used only for new books)
- Rows matching an existing ISBN **update** that book (blank fields left
  unchanged); rows without ISBN always create new books
- Encoding: UTF-8 (BOM tolerated); limits: 2 MiB and 1000 data rows
  (`IMPORT_MAX_FILE_BYTES`, `IMPORT_MAX_ROWS`)

## Open Library lookup

The *Add book* page can fetch title/author/publisher/year/cover from Open
Library by ISBN. Properties:

- Runs **only** on an explicit staff lookup action — never during page
  rendering
- 5-second timeout, 1 MB response cap, defensive parsing
- Positive and negative results cached through Django's cache framework
  (defaults: 6 h / 1 h)
- Any failure (timeout, HTTP error, rate limit, malformed body, no network)
  degrades to a friendly message; the book can always be added manually

## AI features (Z.ai GLM API)

The AI features (assistant, catalog enrichment) are **optional**. Everything
works without configuration; the assistant shows a clear "not configured"
state and enrichment hides its button.

Setup:

1. Get an API key at <https://z.ai/manage-apikey/apikey-list> (the API is
   OpenAI-compatible: `POST {ZAI_API_BASE}/chat/completions` with a Bearer
   token).
2. Set `ZAI_API_KEY` in the environment (never in git; see `.env.example`).
3. Optionally tune `ZAI_MODEL` (default `glm-5.3-flash`), `ZAI_API_BASE`,
   `ZAI_TIMEOUT_SECONDS`, `ZAI_MAX_OUTPUT_TOKENS`, and the assistant limits
   `AI_CHAT_REQUESTS_PER_HOUR` / `AI_CHAT_MAX_MESSAGE_CHARS`.

Security model:

- The model never touches the database directly. `apps/assistant/tools.py`
  exposes a small set of **read-only, permission-scoped** lookups; member
  functions take the signed-in member's profile and filter by it, so another
  member's records are unreachable by construction.
- Answers must stick to the tool-provided data; the model cannot issue,
  return, renew or cancel anything.
- AI output is treated as untrusted input: rendered via `textContent`
  (never `innerHTML`), suggestions are advisory until a librarian saves the
  standard (validated) edit form.
- Timeouts, HTTP errors and malformed responses map to friendly, retryable
  UI states; API keys and member data are never logged.

## Scheduled notifications

Cron (every 5–15 minutes is fine — the sweep is idempotent and cheap):

```
*/10 * * * *  cd /path/to/app && .venv/bin/python manage.py send_notifications
```

Individual passes: `--reminders`, `--overdue`, `--deadlines`, `--retry`.
Tuning: `NOTIFICATION_REMINDER_DAYS_AHEAD` (default 2),
`NOTIFICATION_DEADLINE_REMINDER_HOURS` (default 24),
`NOTIFICATION_SWEEP_BATCH_LIMIT` (default 500 per pass).

## Audit trail

`record_audit()` records actor, dotted action slug (e.g.
`circulation.loan.returned`), object reference and a small sanitised JSON
detail for every important operation. Rows are append-only: the model
declares `default_permissions = ("view",)` and Django Admin is read-only.
Failed logins are recorded via the `user_login_failed` signal (username
only — never passwords). Browse at `/audit/` (staff).

## Email configuration

Development uses the console backend by default (emails print to the
runserver console). For deployment:

```
DJANGO_EMAIL_BACKEND=smtp
DJANGO_EMAIL_HOST=smtp.example.org
DJANGO_EMAIL_PORT=587
DJANGO_EMAIL_HOST_USER=...
DJANGO_EMAIL_HOST_PASSWORD=...     # never commit; keep in the environment
DJANGO_EMAIL_USE_TLS=True
DJANGO_DEFAULT_FROM_EMAIL=Library <no-reply@example.org>
```

Every notification is idempotent per (loan|reservation, kind): the
`NotificationLog` row is both the dedup marker and the delivery history
(status, attempts, sanitised last error). Failed deliveries are retried by
the scheduled sweep up to `NOTIFICATION_MAX_ATTEMPTS` (default 3) and then
marked abandoned. Failures are logged without recipient addresses (SMTP
errors are email-masked before logging) and never break the triggering
workflow. Scheduling is deliberately cron-based — no Celery/Redis.

## Environment variables

All deployment-specific values come from environment variables (see
`.env.example` for the full list and defaults). Notable:

| Variable | Default | Purpose |
|---|---|---|
| `DJANGO_DEBUG` | `False` | Must stay false in production |
| `DJANGO_SECRET_KEY` | — | **Required** when `DEBUG=false` (server refuses to boot otherwise) |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,testserver` | Comma-separated |
| `DJANGO_DB_NAME` | `db.sqlite3` | SQLite file path (persistent volume in production) |
| `DJANGO_DB_TIMEOUT_SECONDS` | `20` | SQLite busy timeout for competing writers |
| `DJANGO_SECURE_SSL_REDIRECT` | `True` when DEBUG=false | Set false behind a proxy doing redirection at the edge |
| `ZAI_API_KEY` | — | Optional. Enables the AI assistant and catalog enrichment |
| `ZAI_MODEL` | `glm-5.3-flash` | GLM model id (see [docs.z.ai](https://docs.z.ai/)) |
| `NOTIFICATION_MAX_ATTEMPTS` | `3` | Retry budget per notification |
| `NOTIFICATION_REMINDER_DAYS_AHEAD` | `2` | Due-soon reminder window (days) |

## Deployment notes

- **Database**: SQLite only. Point `DJANGO_DB_NAME` at persistent local
  storage (never an ephemeral filesystem, never a network share shared by
  multiple instances). Run `python manage.py migrate` against the production
  database only after a verified backup. See `docs/DEPLOYMENT.md`.
- **Static files**: `python manage.py collectstatic` (serves from
  `DJANGO_STATIC_ROOT`, default `staticfiles/`). Media uploads are not used.
- **Security defaults** (active when `DEBUG=false`): HSTS with preload,
  SSL redirect, secure + HttpOnly cookies, `X-Frame-Options: DENY`,
  `SECURE_REFERRER_POLICY=same-origin`, nosniff. Verify with
  `python manage.py check --deploy`.
- **Concurrency**: one application instance per SQLite file. Services take
  the write lock as the first statement of their transaction and use a
  bounded retry, so competing borrowers/payers queue instead of failing or
  racing (see `docs/ARCHITECTURE.md`). Do not run multiple replicas against
  the same file.
- **Health check**: `GET /healthz/` returns a minimal JSON status.
- **Cache**: per-process `LocMemCache` by default. For multi-process
  deployments configure a shared cache backend so Open Library responses are
  reused across workers.

## UI design system

The interface uses a restrained academic-library palette defined as CSS
variables in `static/css/site.css`: Deep Forest Green `#173F35` (structure),
Emerald Green `#237A57` (primary actions), Warm Cream `#F7F3E8` (page),
Soft Beige `#E8DDC7` (surfaces), Dark Charcoal `#242824` (text), Muted Gold
`#C6A15B` (accents), White cards. Serif headings, sans-serif controls,
server-rendered SVG charts, responsive stacked tables on mobile, and
accessibility basics (skip link, `:focus-visible`, `aria` labels, reduced-motion
support) throughout.

## Library policy values

Borrowing/fine rules live in the `LibraryPolicy` model (Admin → Finance) and
are **sample values seeded for development**: 21-day loans, 3-day grace,
0.50/day, 5 active loans, 7-day pickup hold. They are not a real-world policy
— an authorised administrator must review and edit them before production use.

## Known limitations

- Concurrency guarantees are SQLite-specific (single writer + busy timeout +
  write-lock-first services, proven by threaded tests); they do not transfer
  verbatim to other database backends, which this project does not support.
- Notification retries run inside the cron sweep (no separate queue); a
  sweep run is bounded by `NOTIFICATION_SWEEP_BATCH_LIMIT`.
- Fine re-assessment increases an unpaid fine but never retroactively changes
  a fine once payments exist (documented, intentional).
- The catalog UI is server-rendered; the small amount of JavaScript present
  (scan desk, AI assistant chat, metadata suggestions) is progressive
  enhancement with server-side fallbacks. ISBN lookup is a form flow rather
  than live type-ahead.
- AI features require a configured Z.ai API key; without one the assistant is
  intentionally disabled (clearly communicated) rather than half-working.

## CI

`.github/workflows/ci.yml` runs on Python 3.12 with **SQLite only**: Ruff
lint + format check, `compileall`, Django checks (`check` and
`check --deploy`), migration-drift detection, a fresh-database migration
(second run asserted as a no-op), the complete test suite, and the
developer smoke test. No secrets are required by CI.
