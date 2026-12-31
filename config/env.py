"""Environment variable helpers with a fail-loud contract.

A missing or malformed variable must stop the process with a clear message
instead of silently falling back to an insecure or surprising default.
"""

import os
from decimal import Decimal, InvalidOperation


def env_str(name, default=None, *, required=False):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        if required:
            raise ValueError(f"Required environment variable {name} is not set.")
        return default
    return value


def env_int(name, default=None, *, required=False):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        if required:
            raise ValueError(f"Required environment variable {name} is not set.")
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(
            f"Environment variable {name} must be an integer, got {value!r}."
        ) from exc


def env_bool(name, default=False):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    normalized = value.strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(
        f"Environment variable {name} must be a boolean (1/0/true/false), got {value!r}."
    )


def env_decimal(name, default):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    try:
        return Decimal(value)
    except InvalidOperation as exc:
        raise ValueError(
            f"Environment variable {name} must be a decimal number, got {value!r}."
        ) from exc


def env_list(name, default=None):
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return list(default or [])
    return [item.strip() for item in value.split(",") if item.strip()]


def run_production_checks(
    *,
    debug,
    secret_key,
    allowed_hosts,
    database_engine,
    cache_backend,
    email_backend,
):
    """Return the list of configuration problems for this environment.

    Pure function so it can be unit-tested without reloading the settings
    module. An empty list means the configuration is safe to boot with.
    """
    if debug:
        return []

    problems = []
    if not secret_key or "django-insecure" in secret_key:
        problems.append(
            "DJANGO_SECRET_KEY must be set to a real secret when DJANGO_DEBUG is off."
        )
    if not allowed_hosts:
        problems.append(
            "DJANGO_ALLOWED_HOSTS must not be empty when DJANGO_DEBUG is off."
        )
    if "sqlite" in database_engine:
        problems.append(
            "SQLite is the development database. Set DATABASE_* variables to "
            "use PostgreSQL in production."
        )
    if cache_backend in (
        "django.core.cache.backends.locmem.LocMemCache",
        "django.core.cache.backends.dummy.DummyCache",
    ):
        problems.append(
            "LocMem/Dummy caches are per-process and unsafe in production. "
            "Set DJANGO_CACHE=db (and run createcachetable) or another "
            "shared backend."
        )
    if email_backend in (
        "django.core.mail.backends.console.EmailBackend",
        "django.core.mail.backends.locmem.EmailBackend",
    ):
        problems.append(
            "Console/locmem email backends drop messages in production. "
            "Configure the EMAIL_* variables."
        )
    return problems
