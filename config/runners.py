"""Test runners with safety checks for database lifecycle operations."""

import os
from ipaddress import ip_address

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.test.runner import DiscoverRunner

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_SQLITE_ENGINE = "django.db.backends.sqlite3"
_SERVICE_ROUTING_OPTIONS = frozenset({"service", "servicefile", "conninfo"})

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
    if not isinstance(host, str):
        return False
    hosts = host.split(",")
    return bool(hosts) and all(
        candidate.strip().lower() in _LOOPBACK_HOSTS
        for candidate in hosts
    )


def _hostaddr_is_loopback(hostaddr):
    if isinstance(hostaddr, str):
        addresses = hostaddr.split(",")
    elif isinstance(hostaddr, (list, tuple)):
        addresses = hostaddr
    else:
        return False

    if not addresses:
        return False

    try:
        return all(
            ip_address(str(address).strip()).is_loopback
            for address in addresses
        )
    except ValueError:
        return False


def _database_target_is_loopback(config):
    """Return true only when configured and ambient routing stays local."""
    if not _host_is_loopback(config.get("HOST", "")):
        return False

    options = config.get("OPTIONS", {})
    if not isinstance(options, dict):
        return False

    normalized_options = {
        str(key).lower(): value for key, value in options.items()
    }
    if any(key in normalized_options for key in _SERVICE_ROUTING_OPTIONS):
        return False

    options_host = normalized_options.get("host")
    if options_host is not None and not _host_is_loopback(options_host):
        return False

    hostaddr = normalized_options.get("hostaddr")
    if hostaddr is not None and not _hostaddr_is_loopback(hostaddr):
        return False

    for env_name in ("PGHOST", "PGHOSTADDR"):
        environment_target = os.environ.get(env_name)
        if environment_target:
            is_local = (
                _host_is_loopback(environment_target)
                if env_name == "PGHOST"
                else _hostaddr_is_loopback(environment_target)
            )
            if not is_local:
                return False

    return not any(
        os.environ.get(env_name)
        for env_name in ("PGSERVICE", "PGSERVICEFILE")
    )


def assert_test_database_aliases_are_local(aliases=None):
    """Reject non-loopback network database targets before test DB lifecycle.

    Reads settings and routing environment variables without opening database
    connections. SQLite is always allowed; network engines must have only
    explicit loopback destinations and no service-based indirection.
    """
    for alias in _aliases_to_inspect(aliases):
        config = settings.DATABASES[alias]
        engine = config.get("ENGINE", "")
        if _is_sqlite_engine(engine):
            continue
        if not _database_target_is_loopback(config):
            raise ImproperlyConfigured(_REMOTE_TEST_DB_MESSAGE)


class LoopbackOnlyDiscoverRunner(DiscoverRunner):
    """DiscoverRunner that refuses remote test database create/drop.

    setup_databases is the single Django 5.2.18 entry point used before
    create_test_db / clone_test_db. Validate host overrides, libpq service
    routing, and environment defaults here without affecting migrate, check,
    or runserver.
    """

    def setup_databases(self, **kwargs):
        assert_test_database_aliases_are_local(kwargs.get("aliases"))
        return super().setup_databases(**kwargs)
