"""Pure validation for private CoR storage settings."""

from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from django.core.exceptions import ImproperlyConfigured


COR_BACKEND_FILESYSTEM = "filesystem"
COR_BACKEND_SUPABASE_S3 = "supabase_s3"
SUPPORTED_COR_BACKENDS = frozenset({
    COR_BACKEND_FILESYSTEM,
    COR_BACKEND_SUPABASE_S3,
})

DEFAULT_S3_CONNECT_TIMEOUT = 3
DEFAULT_S3_READ_TIMEOUT = 5
DEFAULT_S3_MAX_ATTEMPTS = 2
DEFAULT_S3_DOWNLOAD_ATTEMPTS = 1

_TRUE_VALUES = frozenset({"true", "1", "yes"})
_FALSE_VALUES = frozenset({"false", "0", "no"})


@dataclass(frozen=True)
class CorStorageConfig:
    """Validated configuration for private CoR storage backends."""

    backend: str
    filesystem_root: Path | None
    allow_legacy_bare_fs_refs: bool
    uploads_enabled: bool
    supabase_bucket: str
    supabase_endpoint: str
    supabase_region: str
    supabase_access_key_id: str
    supabase_secret_access_key: str
    s3_connect_timeout: int
    s3_read_timeout: int
    s3_total_max_attempts: int
    s3_download_attempts: int


def _parse_bool_env(env, name, *, default=False):
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        return default
    normalized = str(raw).strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise ImproperlyConfigured(f"{name} must be a boolean value.")


def _parse_bounded_int_env(env, name, *, default, minimum, maximum):
    raw = env.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        value = int(str(raw).strip())
    except ValueError as error:
        raise ImproperlyConfigured(
            f"{name} must be an integer between {minimum} and {maximum}."
        ) from error
    if value < minimum or value > maximum:
        raise ImproperlyConfigured(
            f"{name} must be between {minimum} and {maximum}."
        )
    return value


def validate_supabase_s3_endpoint(endpoint):
    """Validate an HTTPS S3 endpoint URL without exposing its value in errors."""
    if not isinstance(endpoint, str):
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must be a valid HTTPS URL."
        )
    if any(ch in ("\r", "\n", "\0") or (not ch.isprintable()) for ch in endpoint):
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must not contain control characters."
        )
    value = endpoint.strip()
    if not value:
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must be a valid HTTPS URL."
        )
    if any(ch.isspace() for ch in value):
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must not contain whitespace or control characters."
        )
    if "?" in value or "#" in value:
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must not include a query string or fragment."
        )

    try:
        parsed = urlsplit(value)
    except ValueError as error:
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must be a valid HTTPS URL."
        ) from error

    if parsed.scheme.lower() != "https":
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must use the https scheme."
        )
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must not contain embedded credentials."
        )
    if not parsed.hostname:
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must include a valid hostname."
        )
    try:
        port = parsed.port
    except ValueError as error:
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT contains an invalid port."
        ) from error
    if port is not None and (port < 1 or port > 65535):
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT contains an invalid port."
        )
    if parsed.query or parsed.fragment:
        raise ImproperlyConfigured(
            "SUPABASE_S3_ENDPOINT must not include a query string or fragment."
        )

    return value


def _resolve_filesystem_root(env, *, debug, base_dir, required):
    raw_root = env.get("PRIVATE_COR_STORAGE_ROOT")
    if not raw_root or not str(raw_root).strip():
        if not required:
            return None
        if not debug:
            raise ImproperlyConfigured(
                "PRIVATE_COR_STORAGE_ROOT must be explicitly configured when "
                "DJANGO_DEBUG=False."
            )
        root_path = Path(base_dir).parent / "private_cor_storage"
    else:
        root_path = Path(str(raw_root).strip()).expanduser()

    if not root_path.is_absolute():
        root_path = Path(base_dir) / root_path
    return root_path.resolve()


def build_cor_storage_config(env, debug, *, base_dir=None):
    """Validate and build CoR storage configuration from an environment mapping."""
    if base_dir is None:
        base_dir = Path(__file__).resolve().parent.parent

    backend = (
        str(env.get("PRIVATE_COR_STORAGE_BACKEND", COR_BACKEND_FILESYSTEM))
        .strip()
        .lower()
    )
    if backend not in SUPPORTED_COR_BACKENDS:
        raise ImproperlyConfigured(
            "PRIVATE_COR_STORAGE_BACKEND must be either "
            "'filesystem' or 'supabase_s3'."
        )

    allow_legacy_bare_fs_refs = _parse_bool_env(
        env,
        "PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS",
        default=False,
    )

    uploads_enabled = _parse_bool_env(
        env,
        "PRIVATE_COR_UPLOADS_ENABLED",
        default=True,
    )

    filesystem_root = _resolve_filesystem_root(
        env,
        debug=debug,
        base_dir=base_dir,
        required=(backend == COR_BACKEND_FILESYSTEM or allow_legacy_bare_fs_refs),
    )

    supabase_bucket = str(env.get("SUPABASE_COR_BUCKET", "")).strip()
    raw_supabase_endpoint = env.get("SUPABASE_S3_ENDPOINT", "")
    supabase_endpoint = (
        raw_supabase_endpoint.strip()
        if isinstance(raw_supabase_endpoint, str)
        else ""
    )
    supabase_region = str(env.get("SUPABASE_S3_REGION", "")).strip()
    supabase_access_key_id = str(env.get("SUPABASE_S3_ACCESS_KEY_ID", "")).strip()
    supabase_secret_access_key = str(
        env.get("SUPABASE_S3_SECRET_ACCESS_KEY", "")
    ).strip()

    if backend == COR_BACKEND_SUPABASE_S3:
        required_supabase = (
            ("SUPABASE_COR_BUCKET", supabase_bucket),
            ("SUPABASE_S3_ENDPOINT", supabase_endpoint),
            ("SUPABASE_S3_REGION", supabase_region),
            ("SUPABASE_S3_ACCESS_KEY_ID", supabase_access_key_id),
            ("SUPABASE_S3_SECRET_ACCESS_KEY", supabase_secret_access_key),
        )
        missing = [name for name, value in required_supabase if not value]
        if missing:
            raise ImproperlyConfigured(
                "Supabase CoR storage requires: " + ", ".join(missing)
            )
        supabase_endpoint = validate_supabase_s3_endpoint(raw_supabase_endpoint)
    elif supabase_endpoint or (
        isinstance(raw_supabase_endpoint, str) and raw_supabase_endpoint != ""
    ):
        supabase_endpoint = validate_supabase_s3_endpoint(raw_supabase_endpoint)

    s3_connect_timeout = _parse_bounded_int_env(
        env,
        "SUPABASE_S3_CONNECT_TIMEOUT",
        default=DEFAULT_S3_CONNECT_TIMEOUT,
        minimum=1,
        maximum=30,
    )
    s3_read_timeout = _parse_bounded_int_env(
        env,
        "SUPABASE_S3_READ_TIMEOUT",
        default=DEFAULT_S3_READ_TIMEOUT,
        minimum=1,
        maximum=30,
    )
    s3_total_max_attempts = _parse_bounded_int_env(
        env,
        "SUPABASE_S3_MAX_ATTEMPTS",
        default=DEFAULT_S3_MAX_ATTEMPTS,
        minimum=1,
        maximum=3,
    )
    s3_download_attempts = _parse_bounded_int_env(
        env,
        "SUPABASE_S3_DOWNLOAD_ATTEMPTS",
        default=DEFAULT_S3_DOWNLOAD_ATTEMPTS,
        minimum=1,
        maximum=3,
    )

    return CorStorageConfig(
        backend=backend,
        filesystem_root=filesystem_root,
        allow_legacy_bare_fs_refs=allow_legacy_bare_fs_refs,
        uploads_enabled=uploads_enabled,
        supabase_bucket=supabase_bucket,
        supabase_endpoint=supabase_endpoint,
        supabase_region=supabase_region,
        supabase_access_key_id=supabase_access_key_id,
        supabase_secret_access_key=supabase_secret_access_key,
        s3_connect_timeout=s3_connect_timeout,
        s3_read_timeout=s3_read_timeout,
        s3_total_max_attempts=s3_total_max_attempts,
        s3_download_attempts=s3_download_attempts,
    )
