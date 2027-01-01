"""
Django settings for the Library Catalog & Borrowing System.

Configuration philosophy
------------------------
* Safe defaults: ``DEBUG`` defaults to ``False`` and the production security
  headers are enabled whenever ``DEBUG`` is off.
* All deployment-specific values come from environment variables (optionally
  from a ``.env`` file placed next to ``manage.py`` -- see ``.env.example``).
* A ``DJANGO_SECRET_KEY`` is **required** when ``DEBUG`` is ``False``; the
  insecure fallback below exists only so a fresh development checkout runs.
* Local development works with no SMTP server and no Open Library access.
"""

from __future__ import annotations

import os
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from dotenv import load_dotenv

# ---------------------------------------------------------------------------
# Paths & environment loading
# ---------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent

# Loads .env only when the file exists; never overrides real env vars.
load_dotenv(BASE_DIR / ".env")


def env_str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def env_bool(name: str, default: str = "False") -> bool:
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ImproperlyConfigured(f"Environment variable {name!r} must be an integer.") from exc


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.getenv(name, default).split(",") if item.strip()]


# ---------------------------------------------------------------------------
# Core
# ---------------------------------------------------------------------------
SECRET_KEY = env_str("DJANGO_SECRET_KEY")
DEBUG = env_bool("DJANGO_DEBUG")

if not SECRET_KEY:
    if DEBUG:
        # Development-only fallback. Production (DEBUG=False) refuses to boot.
        SECRET_KEY = "django-insecure-development-key-not-for-production-use"
    else:
        raise ImproperlyConfigured(
            "DJANGO_SECRET_KEY must be set in the environment when DJANGO_DEBUG is false."
        )

ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1,testserver")
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    # Project apps
    "apps.catalog",
    "apps.members",
    "apps.circulation",
    "apps.finance",
    "apps.imports",
    "apps.notifications",
    "apps.analytics",
    "apps.recommendations",
    "apps.audit",
    "apps.assistant",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.context_processors.pagination_context",
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
# SQLite is the ONLY supported database backend, by explicit project decision.
# The busy timeout makes writers wait (instead of failing immediately with
# "database is locked") when another connection holds the write lock; the
# serialised-writer model is what provides mutual exclusion for the
# circulation/finance services on this backend. See docs/ARCHITECTURE.md.
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": BASE_DIR / env_str("DJANGO_DB_NAME", "db.sqlite3"),
        "OPTIONS": {
            "timeout": env_int("DJANGO_DB_TIMEOUT_SECONDS", 20),
        },
    }
}

# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 10},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "home"
LOGOUT_REDIRECT_URL = "home"

# ---------------------------------------------------------------------------
# Internationalisation / localisation
# ---------------------------------------------------------------------------
LANGUAGE_CODE = "en-us"
TIME_ZONE = env_str("DJANGO_TIME_ZONE", "UTC")
USE_I18N = True
USE_TZ = True

# ---------------------------------------------------------------------------
# Static files
# ---------------------------------------------------------------------------
STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / env_str("DJANGO_STATIC_ROOT", "staticfiles")

# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------
# Development default: console backend (mail prints to the runserver console).
# Shorthands: "console" and "smtp" map to Django's backends; any other value
# is treated as a full dotted module path.
_EMAIL_BACKEND_SHORTHANDS = {
    "console": "django.core.mail.backends.console.EmailBackend",
    "smtp": "django.core.mail.backends.smtp.EmailBackend",
}
_EMAIL_BACKEND_RAW = env_str("DJANGO_EMAIL_BACKEND", "console")
EMAIL_BACKEND = _EMAIL_BACKEND_SHORTHANDS.get(
    _EMAIL_BACKEND_RAW.lower(),
    _EMAIL_BACKEND_RAW or "django.core.mail.backends.console.EmailBackend",
)
EMAIL_HOST = env_str("DJANGO_EMAIL_HOST", "localhost")
EMAIL_PORT = env_int("DJANGO_EMAIL_PORT", 25)
EMAIL_HOST_USER = env_str("DJANGO_EMAIL_HOST_USER")
EMAIL_HOST_PASSWORD = env_str("DJANGO_EMAIL_HOST_PASSWORD")
EMAIL_USE_TLS = env_bool("DJANGO_EMAIL_USE_TLS")
EMAIL_USE_SSL = env_bool("DJANGO_EMAIL_USE_SSL")
EMAIL_TIMEOUT = env_int("DJANGO_EMAIL_TIMEOUT", 10)
DEFAULT_FROM_EMAIL = env_str("DJANGO_DEFAULT_FROM_EMAIL", "Library <no-reply@example.org>")
SERVER_EMAIL = DEFAULT_FROM_EMAIL
ADMINS = []  # Populate DJANGO_ADMINS for production error mail if desired.

# ---------------------------------------------------------------------------
# Cache
# ---------------------------------------------------------------------------
# Local default is per-process LocMemCache. For multi-process deployments
# configure a shared backend (e.g. Redis) by overriding CACHES in a
# deployment settings module. All Open Library caching goes through this API.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "library-default",
    }
}

# ---------------------------------------------------------------------------
# Cross-cutting app configuration
# ---------------------------------------------------------------------------
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Open Library integration (see apps/catalog/openlibrary.py)
OPENLIBRARY_TIMEOUT_SECONDS = env_int("OPENLIBRARY_TIMEOUT_SECONDS", 5)
OPENLIBRARY_CACHE_TTL_SECONDS = env_int("OPENLIBRARY_CACHE_TTL_SECONDS", 6 * 3600)
OPENLIBRARY_NEGATIVE_CACHE_TTL_SECONDS = env_int("OPENLIBRARY_NEGATIVE_CACHE_TTL_SECONDS", 3600)

# CSV import limits (see apps/imports/services.py)
IMPORT_MAX_FILE_BYTES = env_int("IMPORT_MAX_FILE_BYTES", 2 * 1024 * 1024)
IMPORT_MAX_ROWS = env_int("IMPORT_MAX_ROWS", 1000)

# Notifications (see apps/notifications/services.py). The sweep itself runs via
# the cron-friendly `python manage.py send_notifications` command.
NOTIFICATION_MAX_ATTEMPTS = env_int("NOTIFICATION_MAX_ATTEMPTS", 3)
NOTIFICATION_REMINDER_DAYS_AHEAD = env_int("NOTIFICATION_REMINDER_DAYS_AHEAD", 2)
NOTIFICATION_DEADLINE_REMINDER_HOURS = env_int("NOTIFICATION_DEADLINE_REMINDER_HOURS", 24)
NOTIFICATION_SWEEP_BATCH_LIMIT = env_int("NOTIFICATION_SWEEP_BATCH_LIMIT", 500)

# Z.ai GLM API (see apps/assistant/glm.py). Without ZAI_API_KEY every AI
# feature degrades gracefully: the assistant page shows a "not configured"
# state and natural-language search falls back to the rule-based parser.
ZAI_API_KEY = env_str("ZAI_API_KEY")
ZAI_API_BASE = env_str("ZAI_API_BASE", "https://api.z.ai/api/paas/v4")
ZAI_MODEL = env_str("ZAI_MODEL", "glm-5.3-flash")
ZAI_TIMEOUT_SECONDS = env_int("ZAI_TIMEOUT_SECONDS", 20)
ZAI_MAX_OUTPUT_TOKENS = env_int("ZAI_MAX_OUTPUT_TOKENS", 700)
# Per-user rolling-window limits for AI chat (server-side, cache-based).
AI_CHAT_REQUESTS_PER_HOUR = env_int("AI_CHAT_REQUESTS_PER_HOUR", 20)
AI_CHAT_MAX_MESSAGE_CHARS = env_int("AI_CHAT_MAX_MESSAGE_CHARS", 1000)
AI_CHAT_HISTORY_TURNS = env_int("AI_CHAT_HISTORY_TURNS", 8)

# ---------------------------------------------------------------------------
# Security headers & cookie policy
# ---------------------------------------------------------------------------
# Everything below is production-grade by default and can be relaxed only via
# explicit environment variables. We never weaken settings just to make local
# tests pass -- the test suite runs against these same settings.
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SESSION_COOKIE_HTTPONLY = True

if not DEBUG:
    SECURE_HSTS_SECONDS = env_int("DJANGO_SECURE_HSTS_SECONDS", 31536000)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
    SECURE_SSL_REDIRECT = env_bool("DJANGO_SECURE_SSL_REDIRECT", "True")
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------
# Keep logs free of secrets and personal data: notification delivery problems
# are logged with loan identifiers only, never recipient addresses.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "concise": {
            "format": "{levelname} {name} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "concise",
        },
    },
    "loggers": {
        "library": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "library.notifications": {
            "handlers": ["console"],
            "level": "WARNING",
            "propagate": False,
        },
    },
}
