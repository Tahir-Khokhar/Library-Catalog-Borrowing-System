"""Django settings for the Library Catalog & Borrowing System.

Development defaults are safe for local play; when DJANGO_DEBUG is off the
module refuses to boot unless the configuration is production-grade
(see config.env.run_production_checks). No secrets are ever hard-coded.
"""

from decimal import Decimal
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured

from .env import (
    env_bool,
    env_decimal,
    env_int,
    env_list,
    env_str,
    run_production_checks,
)

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = env_bool("DJANGO_DEBUG", default=False)
SECRET_KEY = env_str(
    "DJANGO_SECRET_KEY",
    default="django-insecure-library-dev-key-not-for-production" if DEBUG else None,
)
ALLOWED_HOSTS = env_list(
    "DJANGO_ALLOWED_HOSTS", default=["localhost", "127.0.0.1"] if DEBUG else []
)

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "import_export",
    "catalog.apps.CatalogConfig",
    "members.apps.MembersConfig",
    "circulation.apps.CirculationConfig",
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
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Database: SQLite for development, PostgreSQL for production.
DATABASE_ENGINE_NAME = env_str("DATABASE_ENGINE", default="sqlite")
if DATABASE_ENGINE_NAME == "sqlite":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }
elif DATABASE_ENGINE_NAME == "postgres":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": env_str("DATABASE_NAME", required=True),
            "USER": env_str("DATABASE_USER", required=True),
            "PASSWORD": env_str("DATABASE_PASSWORD", required=True),
            "HOST": env_str("DATABASE_HOST", default="localhost"),
            "PORT": env_str("DATABASE_PORT", default="5432"),
        }
    }
else:
    raise ImproperlyConfigured(
        f"DATABASE_ENGINE must be 'sqlite' or 'postgres', got {DATABASE_ENGINE_NAME!r}."
    )

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# Cache: locmem is fine for a single dev process, but the ISBN lookups rely on
# the cache being shared across workers in production, so the check above
# refuses to boot with locmem outside DEBUG.
CACHE_CHOICE = env_str("DJANGO_CACHE", default="locmem")
if CACHE_CHOICE == "locmem":
    CACHES = {
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}
    }
elif CACHE_CHOICE == "db":
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.db.DatabaseCache",
            "LOCATION": "library_cache_table",
        }
    }
else:
    raise ImproperlyConfigured(
        f"DJANGO_CACHE must be 'locmem' or 'db', got {CACHE_CHOICE!r}."
    )

# Email: console backend while developing, real SMTP in production.
if DEBUG:
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = env_str("EMAIL_HOST", required=True)
    EMAIL_PORT = env_int("EMAIL_PORT", default=587)
    EMAIL_HOST_USER = env_str("EMAIL_HOST_USER", required=True)
    EMAIL_HOST_PASSWORD = env_str("EMAIL_HOST_PASSWORD", required=True)
    EMAIL_USE_TLS = env_bool("EMAIL_USE_TLS", default=True)

# --------------------------------------------------------------------------- #
# Library policy (all tweakable through the environment)                      #
# --------------------------------------------------------------------------- #
LIBRARY_LOAN_PERIOD_DAYS = env_int("LIBRARY_LOAN_PERIOD_DAYS", default=14)
LIBRARY_RENEWAL_PERIOD_DAYS = env_int("LIBRARY_RENEWAL_PERIOD_DAYS", default=14)
LIBRARY_MAX_RENEWALS = env_int("LIBRARY_MAX_RENEWALS", default=2)
LIBRARY_FINE_PER_DAY = env_decimal("LIBRARY_FINE_PER_DAY", default=Decimal("0.50"))
# Members owing more than this cannot borrow until the fines are settled.
LIBRARY_FINE_BORROW_LIMIT = env_decimal(
    "LIBRARY_FINE_BORROW_LIMIT", default=Decimal("5.00")
)
LIBRARY_RESERVATION_HOLD_DAYS = env_int("LIBRARY_RESERVATION_HOLD_DAYS", default=3)
LIBRARY_CARD_VALIDITY_DAYS = env_int("LIBRARY_CARD_VALIDITY_DAYS", default=730)
LIBRARY_SEND_EMAILS = env_bool("LIBRARY_SEND_EMAILS", default=True)

DEFAULT_FROM_EMAIL = env_str(
    "LIBRARY_FROM_EMAIL", default="library-noreply@example.com"
)
EMAIL_SUBJECT_PREFIX = "[Library] "

LANGUAGE_CODE = "en-us"
TIME_ZONE = env_str("DJANGO_TIME_ZONE", default="UTC")
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "circulation:dashboard"
LOGOUT_REDIRECT_URL = "catalog:book_list"

# Fail-safe: refuse to boot a non-development server with a development
# configuration (secret key, hosts, database, cache or email backend).
_CONFIGURATION_PROBLEMS = run_production_checks(
    debug=DEBUG,
    secret_key=SECRET_KEY,
    allowed_hosts=ALLOWED_HOSTS,
    database_engine=DATABASES["default"]["ENGINE"],
    cache_backend=CACHES["default"]["BACKEND"],
    email_backend=EMAIL_BACKEND,
)
if _CONFIGURATION_PROBLEMS:
    raise ImproperlyConfigured(
        "Refusing to start with this configuration:\n- "
        + "\n- ".join(_CONFIGURATION_PROBLEMS)
    )
