"""Unit tests for the fail-loud environment helpers and production gate."""

from django.test import SimpleTestCase

from config.env import (
    env_bool,
    env_int,
    env_list,
    run_production_checks,
)


class EnvHelperTests(SimpleTestCase):
    def test_env_int_rejects_garbage_loudly(self):
        with self.settings():
            import os

            os.environ["TEST_FAKE_INT"] = "fourteen"
            try:
                with self.assertRaisesMessage(ValueError, "TEST_FAKE_INT"):
                    env_int("TEST_FAKE_INT", default=14)
            finally:
                del os.environ["TEST_FAKE_INT"]

    def test_env_bool_rejects_garbage_loudly(self):
        import os

        os.environ["TEST_FAKE_BOOL"] = "maybe"
        try:
            with self.assertRaisesMessage(ValueError, "TEST_FAKE_BOOL"):
                env_bool("TEST_FAKE_BOOL", default=True)
        finally:
            del os.environ["TEST_FAKE_BOOL"]

    def test_env_int_returns_default_when_unset(self):
        self.assertEqual(env_int("TEST_UNSET_INT", default=7), 7)

    def test_env_list_splits_and_strips(self):
        import os

        os.environ["TEST_FAKE_HOSTS"] = " a.com , b.com ,"
        try:
            self.assertEqual(env_list("TEST_FAKE_HOSTS"), ["a.com", "b.com"])
        finally:
            del os.environ["TEST_FAKE_HOSTS"]


PRODUCTION_CHECKS = dict(
    debug=False,
    secret_key="real-secret-key",
    allowed_hosts=["library.example.com"],
    database_engine="django.db.backends.postgresql",
    cache_backend="django.core.cache.backends.db.DatabaseCache",
    email_backend="django.core.mail.backends.smtp.EmailBackend",
)


class ProductionCheckTests(SimpleTestCase):
    def test_valid_production_configuration_passes(self):
        self.assertEqual(run_production_checks(**PRODUCTION_CHECKS), [])

    def test_insecure_secret_key_is_refused(self):
        problems = run_production_checks(
            **{**PRODUCTION_CHECKS, "secret_key": "django-insecure-oops"}
        )
        self.assertTrue(any("SECRET_KEY" in p for p in problems))

    def test_empty_allowed_hosts_is_refused(self):
        problems = run_production_checks(**{**PRODUCTION_CHECKS, "allowed_hosts": []})
        self.assertTrue(any("ALLOWED_HOSTS" in p for p in problems))

    def test_sqlite_is_refused_in_production(self):
        problems = run_production_checks(
            **{
                **PRODUCTION_CHECKS,
                "database_engine": "django.db.backends.sqlite3",
            }
        )
        self.assertTrue(any("SQLite" in p for p in problems))

    def test_locmem_cache_is_refused_in_production(self):
        problems = run_production_checks(
            **{
                **PRODUCTION_CHECKS,
                "cache_backend": "django.core.cache.backends.locmem.LocMemCache",
            }
        )
        self.assertTrue(any("cache" in p for p in problems))

    def test_console_email_is_refused_in_production(self):
        problems = run_production_checks(
            **{
                **PRODUCTION_CHECKS,
                "email_backend": "django.core.mail.backends.console.EmailBackend",
            }
        )
        self.assertTrue(any("email" in p for p in problems))

    def test_development_mode_skips_all_checks(self):
        """DEBUG=True is the development escape hatch."""
        self.assertEqual(
            run_production_checks(
                debug=True,
                secret_key=None,
                allowed_hosts=[],
                database_engine="django.db.backends.sqlite3",
                cache_backend="django.core.cache.backends.locmem.LocMemCache",
                email_backend="django.core.mail.backends.console.EmailBackend",
            ),
            [],
        )
