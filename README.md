# Library Catalog & Borrowing System

A production-oriented, server-rendered Django application for running a small
library: catalog management with ISBN integrity, member accounts with library
cards, physical-copy circulation (issue/return), a FIFO reservation queue,
configurable overdue fines with an auditable payment ledger, a validated CSV
bulk import, and due-date email notifications.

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
| **Notifications** | Due-date email on issue, sent via `transaction.on_commit` (never before the loan is durable), idempotent per loan, failures logged without personal data |
| **Admin** | Full Django Admin with search/filters, guarded actions (no fine/payment deletion; payments read-only) |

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
  notifications/ NotificationLog; email service + thin on_commit signal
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
- No database server required for development (SQLite). For production,
  PostgreSQL is recommended (see *Deployment notes*).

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

Delivery is at-most-once per loan (a `NotificationLog` row is the
idempotency marker). Failures are logged (loan id only — never recipient
addresses) and never break loan issuance. A production deployment wanting
retries should add a queue (Celery/RQ) — deliberately out of scope here.

## Environment variables

All deployment-specific values come from environment variables (see
`.env.example` for the full list and defaults). Notable:

| Variable | Default | Purpose |
|---|---|---|
| `DJANGO_DEBUG` | `False` | Must stay false in production |
| `DJANGO_SECRET_KEY` | — | **Required** when `DEBUG=false` (server refuses to boot otherwise) |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,testserver` | Comma-separated |
| `DJANGO_DB_ENGINE` | SQLite | Set `postgres` + `DJANGO_DB_*` for PostgreSQL |
| `DJANGO_SECURE_SSL_REDIRECT` | `True` when DEBUG=false | Set false behind a proxy doing redirection at the edge |

## Deployment notes

- **Database**: PostgreSQL recommended. Configure with `DJANGO_DB_ENGINE=postgres`
  and the companion variables; run `python manage.py migrate` against the
  production database only after a verified backup.
- **Static files**: `python manage.py collectstatic` (serves from
  `DJANGO_STATIC_ROOT`, default `staticfiles/`). Media uploads are not used.
- **Security defaults** (active when `DEBUG=false`): HSTS with preload,
  SSL redirect, secure + HttpOnly cookies, `X-Frame-Options: DENY`,
  `SECURE_REFERRER_POLICY=same-origin`, nosniff. Verify with
  `python manage.py check --deploy`.
- **Concurrency**: PostgreSQL provides real row locks (`SELECT ... FOR UPDATE`)
  in the circulation/finance services. SQLite is fine for development and
  single-process deployments; its single-writer locking gives equivalent
  serialisation but not multi-host concurrency. Do not run a busy production
  library on SQLite.
- **Health check**: `GET /healthz/` returns a minimal JSON status.
- **Cache**: per-process `LocMemCache` by default. For multi-process
  deployments configure a shared cache backend so Open Library responses are
  reused across workers.

## Library policy values

Borrowing/fine rules live in the `LibraryPolicy` model (Admin → Finance) and
are **sample values seeded for development**: 21-day loans, 3-day grace,
0.50/day, 5 active loans, 7-day pickup hold. They are not a real-world policy
— an authorised administrator must review and edit them before production use.

## Known limitations

- SQLite only proves single-writer serialisation, not PostgreSQL concurrency;
  the services are written for both but concurrency tests are SQLite-serial.
- Notification delivery is at-most-once with logged failures; no retry queue.
- Fine re-assessment increases an unpaid fine but never retroactively changes
  a fine once payments exist (documented, intentional).
- The catalog UI is server-rendered with zero JavaScript; ISBN lookup is a
  form flow rather than live type-ahead.

## CI

`.github/workflows/ci.yml` runs: dependency install from pinned
requirements, `manage.py check`, migration-drift check
(`makemigrations --check --dry-run`), `migrate`, and the full test suite on
Python 3.12. No secrets are required by CI.
