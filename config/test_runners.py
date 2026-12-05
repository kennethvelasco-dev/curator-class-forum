"""Regression tests for the loopback-only test database safety guard."""

import os
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase, override_settings

from config.runners import (
    LoopbackOnlyDiscoverRunner,
    assert_test_database_aliases_are_local,
)

_SQLITE = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": ":memory:",
    }
}

_PG_LOOPBACK = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "app_db",
        "USER": "app_user",
        "PASSWORD": "secret-password-value",
        "HOST": "127.0.0.1",
        "PORT": "5432",
        "TEST": {"NAME": "app_db_test"},
    }
}

_PG_REMOTE = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "app_db",
        "USER": "app_user",
        "PASSWORD": "secret-password-value",
        "HOST": "db.example-project.supabase.co",
        "PORT": "5432",
        "TEST": {"NAME": "app_db_test"},
    }
}

_PG_EMPTY_HOST = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "app_db",
        "USER": "app_user",
        "PASSWORD": "secret-password-value",
        "HOST": "",
        "PORT": "5432",
        "TEST": {"NAME": "app_db_test"},
    }
}

_PG_LOOPBACK_REMOTE_HOSTADDR = {
    "default": {
        **_PG_LOOPBACK["default"],
        "HOST": "localhost",
        "OPTIONS": {"hostaddr": "198.51.100.10"},
    }
}


class AssertTestDatabaseAliasesAreLocalTests(SimpleTestCase):
    def setUp(self):
        super().setUp()
        routing_environment = {
            name: ""
            for name in (
                "PGHOST",
                "PGHOSTADDR",
                "PGSERVICE",
                "PGSERVICEFILE",
            )
        }
        environment_patch = patch.dict(os.environ, routing_environment)
        environment_patch.start()
        self.addCleanup(environment_patch.stop)

    @override_settings(DATABASES=_SQLITE)
    def test_sqlite_is_allowed(self):
        assert_test_database_aliases_are_local(None)

    @override_settings(DATABASES=_PG_LOOPBACK)
    def test_loopback_postgres_is_allowed(self):
        assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": {
                **_PG_LOOPBACK["default"],
                "HOST": "localhost",
            }
        }
    )
    def test_localhost_postgres_is_allowed(self):
        assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": {
                **_PG_LOOPBACK["default"],
                "HOST": "::1",
            }
        }
    )
    def test_ipv6_loopback_postgres_is_allowed(self):
        assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": {
                **_PG_LOOPBACK["default"],
                "HOST": "localhost",
                "OPTIONS": {"hostaddr": "127.0.0.1,::1"},
            }
        }
    )
    def test_loopback_hostaddr_is_allowed(self):
        assert_test_database_aliases_are_local(None)

    @override_settings(DATABASES=_PG_LOOPBACK_REMOTE_HOSTADDR)
    def test_loopback_hostname_with_remote_hostaddr_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": {
                **_PG_LOOPBACK["default"],
                "HOST": "localhost",
                "OPTIONS": {"host": "db.example.test"},
            }
        }
    )
    def test_loopback_host_with_remote_options_host_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": {
                **_PG_LOOPBACK["default"],
                "HOST": "localhost",
                "OPTIONS": {"host": "127.0.0.1"},
            }
        }
    )
    def test_loopback_options_host_is_allowed(self):
        assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": {
                **_PG_LOOPBACK["default"],
                "OPTIONS": {"hostaddr": "127.0.0.1,198.51.100.10"},
            }
        }
    )
    def test_mixed_loopback_and_remote_hostaddr_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": {
                **_PG_LOOPBACK["default"],
                "OPTIONS": {"service": "remote-test-service"},
            }
        }
    )
    def test_postgres_service_option_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": {
                **_PG_LOOPBACK["default"],
                "OPTIONS": {"servicefile": "remote-service.conf"},
            }
        }
    )
    def test_postgres_service_file_option_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": {
                **_PG_LOOPBACK["default"],
                "OPTIONS": {"conninfo": "host=db.example.test"},
            }
        }
    )
    def test_postgres_conninfo_option_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_test_database_aliases_are_local(None)

    @override_settings(DATABASES=_PG_LOOPBACK)
    def test_postgres_service_environment_is_rejected(self):
        with patch.dict(os.environ, {"PGSERVICE": "remote-test-service"}):
            with self.assertRaises(ImproperlyConfigured):
                assert_test_database_aliases_are_local(None)

    @override_settings(DATABASES=_PG_LOOPBACK)
    def test_remote_libpq_host_environment_is_rejected(self):
        with patch.dict(os.environ, {"PGHOST": "db.example.test"}):
            with self.assertRaises(ImproperlyConfigured):
                assert_test_database_aliases_are_local(None)

    @override_settings(DATABASES=_PG_LOOPBACK)
    def test_remote_libpq_hostaddr_environment_is_rejected(self):
        with patch.dict(os.environ, {"PGHOSTADDR": "198.51.100.10"}):
            with self.assertRaises(ImproperlyConfigured):
                assert_test_database_aliases_are_local(None)

    @override_settings(DATABASES=_PG_REMOTE)
    def test_remote_postgres_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured) as ctx:
            assert_test_database_aliases_are_local(None)
        message = str(ctx.exception)
        self.assertIn("config.settings_test", message)
        self.assertNotIn("supabase", message.lower())
        self.assertNotIn("db.example-project", message)
        self.assertNotIn("secret-password-value", message)
        self.assertNotIn("app_user", message)

    @override_settings(DATABASES=_PG_EMPTY_HOST)
    def test_empty_postgres_host_is_rejected(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_test_database_aliases_are_local(None)

    @override_settings(DATABASES=_PG_REMOTE)
    def test_empty_aliases_skips_inspection(self):
        # Django 5.2.18: empty aliases means no test databases are created.
        assert_test_database_aliases_are_local({})

    @override_settings(DATABASES=_PG_REMOTE)
    def test_populated_aliases_inspects_only_listed_keys(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_test_database_aliases_are_local({"default": False})

    @override_settings(
        DATABASES={
            "default": _SQLITE["default"],
            "analytics": _PG_REMOTE["default"],
        }
    )
    def test_aliases_none_inspects_all_configured_databases(self):
        with self.assertRaises(ImproperlyConfigured):
            assert_test_database_aliases_are_local(None)

    @override_settings(
        DATABASES={
            "default": _SQLITE["default"],
            "analytics": _PG_REMOTE["default"],
        }
    )
    def test_populated_aliases_can_limit_inspection_to_sqlite_only(self):
        assert_test_database_aliases_are_local({"default": False})


class LoopbackOnlyDiscoverRunnerTests(SimpleTestCase):
    @override_settings(DATABASES=_PG_REMOTE)
    def test_setup_databases_rejects_remote_before_super(self):
        runner = LoopbackOnlyDiscoverRunner(verbosity=0, interactive=False)

        with patch(
            "django.test.runner.DiscoverRunner.setup_databases",
            return_value=[],
        ) as parent_setup:
            with self.assertRaises(ImproperlyConfigured):
                runner.setup_databases(aliases={"default": False})

            parent_setup.assert_not_called()

    @override_settings(DATABASES=_PG_LOOPBACK)
    def test_setup_databases_allows_loopback_and_calls_super(self):
        runner = LoopbackOnlyDiscoverRunner(verbosity=0, interactive=False)
        with patch(
            "django.test.runner.DiscoverRunner.setup_databases",
            return_value=["ok"],
        ) as parent_setup:
            result = runner.setup_databases(aliases={"default": False})
        self.assertEqual(result, ["ok"])
        parent_setup.assert_called_once()

    @override_settings(DATABASES=_SQLITE)
    def test_setup_databases_allows_sqlite_and_calls_super(self):
        runner = LoopbackOnlyDiscoverRunner(verbosity=0, interactive=False)
        with patch(
            "django.test.runner.DiscoverRunner.setup_databases",
            return_value=["ok"],
        ) as parent_setup:
            result = runner.setup_databases(aliases=None)
        self.assertEqual(result, ["ok"])
        parent_setup.assert_called_once()
