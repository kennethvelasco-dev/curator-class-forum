"""Django settings for tests using an isolated local PostgreSQL instance."""

import os

from django.core.exceptions import ImproperlyConfigured

from config.settings import *  # noqa: F403


_required_test_settings = (
    "TEST_POSTGRES_HOST",
    "TEST_POSTGRES_PORT",
    "TEST_POSTGRES_DB",
    "TEST_POSTGRES_USER",
    "TEST_POSTGRES_PASSWORD",
)
_missing_test_settings = [
    name
    for name in _required_test_settings
    if not os.getenv(name, "").strip()
]
if _missing_test_settings:
    raise ImproperlyConfigured(
        "Local PostgreSQL test settings are required: "
        + ", ".join(_missing_test_settings)
    )

_test_host = os.environ["TEST_POSTGRES_HOST"].strip()
if _test_host.lower() not in {"localhost", "127.0.0.1", "::1"}:
    raise ImproperlyConfigured(
        "TEST_POSTGRES_HOST must be localhost, 127.0.0.1, or ::1."
    )

try:
    _test_port = int(os.environ["TEST_POSTGRES_PORT"])
except ValueError as exc:
    raise ImproperlyConfigured(
        "TEST_POSTGRES_PORT must be an integer from 1 to 65535."
    ) from exc
if not 1 <= _test_port <= 65535:
    raise ImproperlyConfigured(
        "TEST_POSTGRES_PORT must be an integer from 1 to 65535."
    )

_test_database_name = os.environ["TEST_POSTGRES_DB"].strip()
if _test_database_name.lower() in {"postgres", "template0", "template1"}:
    raise ImproperlyConfigured(
        "TEST_POSTGRES_DB must be a dedicated, non-system database name."
    )

_base_database = DATABASES["default"]  # noqa: F405
if (
    _base_database["ENGINE"] == "django.db.backends.postgresql"
    and _base_database["NAME"] == _test_database_name
):
    raise ImproperlyConfigured(
        "TEST_POSTGRES_DB must differ from the database configured by "
        "POSTGRES_DB."
    )

_test_user = os.environ["TEST_POSTGRES_USER"].strip()
if (
    _base_database["ENGINE"] == "django.db.backends.postgresql"
    and _base_database["USER"] == _test_user
):
    raise ImproperlyConfigured(
        "TEST_POSTGRES_USER must be a dedicated role, not POSTGRES_USER."
    )

DATABASE_ENGINE = "postgresql"
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": _test_database_name,
        "USER": _test_user,
        "PASSWORD": os.environ["TEST_POSTGRES_PASSWORD"],
        "HOST": _test_host,
        "PORT": _test_port,
        "CONN_MAX_AGE": 0,
        "CONN_HEALTH_CHECKS": False,
        "TEST": {
            "NAME": _test_database_name,
        },
    }
}

# Test database connections are restricted to localhost (validated above), so
# SSL is disabled for the local test database. POSTGRES_SSLMODE is
# intentionally not inherited here: it is required for remote Supabase/
# production connections and must not weaken production security. Production
# uses config.settings, not config.settings_test, so this cannot affect it.
DATABASES["default"].setdefault("OPTIONS", {})["sslmode"] = "disable"
