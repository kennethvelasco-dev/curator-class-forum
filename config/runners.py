"""Test runners with safety checks for database lifecycle operations."""

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test.runner import DiscoverRunner

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_SQLITE_ENGINE = "django.db.backends.sqlite3"

_REMOTE_TEST_DB_MESSAGE = (
    "Creating or destroying test databases is only allowed against a local "
    "database host. Use --settings=config.settings_test with a dedicated "
    "local PostgreSQL instance for automated tests."
)


def _configured_aliases():
    """Return configured database alias names without opening connections."""
    return tuple(settings.DATABASES.keys())


def _aliases_to_inspect(aliases):
    """Resolve which database aliases the guard must validate.

    Mirrors Django 5.2.18 get_unique_databases_and_mirrors semantics:
    - aliases is None: inspect all configured aliases
    - empty mapping/collection: inspect none
    - populated mapping/collection: inspect only the listed alias keys
    """
    if aliases is None:
        return _configured_aliases()
    try:
        keys = tuple(aliases)
    except TypeError as exc:
        raise ImproperlyConfigured(
            "Test runner received an invalid aliases value."
        ) from exc
    if not keys:
        return ()
    configured = set(_configured_aliases())
    return tuple(alias for alias in keys if alias in configured)


def _is_sqlite_engine(engine):
    return (engine or "").strip() == _SQLITE_ENGINE


def _host_is_loopback(host):
    return (host or "").strip().lower() in _LOOPBACK_HOSTS


def assert_test_database_aliases_are_local(aliases=None):
    """Reject non-loopback network database targets before test DB lifecycle.

    Reads only settings.DATABASES (no database connections). SQLite is always
    allowed. Other engines require an explicit loopback HOST.
    """
    for alias in _aliases_to_inspect(aliases):
        config = settings.DATABASES[alias]
        engine = config.get("ENGINE", "")
        if _is_sqlite_engine(engine):
            continue
        host = config.get("HOST", "")
        if not _host_is_loopback(host):
            raise ImproperlyConfigured(_REMOTE_TEST_DB_MESSAGE)


class LoopbackOnlyDiscoverRunner(DiscoverRunner):
    """DiscoverRunner that refuses remote test database create/drop.

    setup_databases is the single Django 5.2.18 entry point used before
    create_test_db / clone_test_db. Validating here blocks remote lifecycle
    without affecting migrate, check, or runserver.
    """

    def setup_databases(self, **kwargs):
        assert_test_database_aliases_are_local(kwargs.get("aliases"))
        return super().setup_databases(**kwargs)
