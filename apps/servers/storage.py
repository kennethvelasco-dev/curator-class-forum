"""Private storage and deletion services for CoR documents."""

from dataclasses import dataclass
import logging
import os
import re
import stat
import tempfile
import uuid
from enum import Enum
from pathlib import Path

from boto3.s3.transfer import TransferConfig
from botocore.config import Config as BotocoreConfig
from botocore.exceptions import ClientError
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, SuspiciousFileOperation
from django.core.files.storage import FileSystemStorage
from storages.backends.s3 import S3Storage

from apps.servers.validators import MAX_COR_FILE_SIZE
from config.storage_settings import (
    COR_BACKEND_FILESYSTEM,
    COR_BACKEND_SUPABASE_S3,
    DEFAULT_S3_CONNECT_TIMEOUT,
    DEFAULT_S3_DOWNLOAD_ATTEMPTS,
    DEFAULT_S3_MAX_ATTEMPTS,
    DEFAULT_S3_READ_TIMEOUT,
    validate_supabase_s3_endpoint,
)


logger = logging.getLogger(__name__)

REF_PREFIX_FILESYSTEM = "fs"
REF_PREFIX_S3 = "s3"
MAX_COR_REF_LENGTH = 255
MAX_COR_KEY_LENGTH = MAX_COR_REF_LENGTH - len(f"{REF_PREFIX_S3}:")
MAX_UUID_NAME_ATTEMPTS = 10
COR_DOWNLOAD_SPOOL_MEMORY_LIMIT = 1024 * 1024
COR_DOWNLOAD_CHUNK_SIZE = 64 * 1024

_BACKEND_TO_PREFIX = {
    COR_BACKEND_FILESYSTEM: REF_PREFIX_FILESYSTEM,
    COR_BACKEND_SUPABASE_S3: REF_PREFIX_S3,
}
_PREFIX_TO_BACKEND = {
    prefix: backend for backend, prefix in _BACKEND_TO_PREFIX.items()
}
_UUID_PDF_RE = re.compile(r"[0-9a-f]{32}\.pdf")


class CorDeletionError(Exception):
    """Raised when a CoR file could not be confirmed absent from storage."""


class InvalidCorReferenceError(ValueError):
    """Raised when a stored CoR reference is malformed or unsupported."""


class CorUploadError(OSError):
    """Raised when a CoR upload fails or violates key-pinning invariants."""


class CorOversizedError(Exception):
    """Raised when a stored CoR object exceeds the maximum allowed size."""


class CorDeletionResult(Enum):
    DELETED = "deleted"
    ALREADY_ABSENT = "already_absent"


@dataclass(frozen=True)
class StoredRef:
    """Backend-qualified reference stored in a CoR model field."""

    backend: str
    key: str
    is_legacy_bare: bool = False

    def __post_init__(self):
        if self.backend not in _BACKEND_TO_PREFIX:
            raise InvalidCorReferenceError("Unsupported CoR storage backend.")
        if not isinstance(self.key, str) or not _UUID_PDF_RE.fullmatch(self.key):
            raise InvalidCorReferenceError("Invalid CoR storage key format.")
        if self.is_legacy_bare and self.backend != COR_BACKEND_FILESYSTEM:
            raise InvalidCorReferenceError(
                "Legacy CoR references must use filesystem storage."
            )

    @property
    def prefix(self):
        return _BACKEND_TO_PREFIX[self.backend]

    def encode(self):
        encoded = f"{self.prefix}:{self.key}"
        if len(encoded) > MAX_COR_REF_LENGTH:
            raise InvalidCorReferenceError(
                "Encoded CoR reference exceeds maximum length."
            )
        return encoded


def encode_cor_ref(backend, key):
    """Encode a validated backend and UUID filename as a stored reference."""
    return StoredRef(backend=backend, key=key).encode()


def _has_unsafe_reference_characters(value):
    return (
        any(ch.isspace() or not ch.isprintable() for ch in value)
        or "/" in value
        or "\\" in value
        or "://" in value
        or "?" in value
        or "#" in value
    )


def parse_cor_ref(raw_ref, *, allow_legacy_bare_fs=None):
    """Parse and strictly validate a stored CoR reference."""
    if not isinstance(raw_ref, str) or not raw_ref:
        raise InvalidCorReferenceError(
            "CoR reference must be a non-empty string."
        )
    if len(raw_ref) > MAX_COR_REF_LENGTH:
        raise InvalidCorReferenceError("CoR reference exceeds maximum length.")
    if _has_unsafe_reference_characters(raw_ref):
        raise InvalidCorReferenceError(
            "CoR reference contains unsafe characters."
        )

    if ":" in raw_ref:
        prefix, key = raw_ref.split(":", 1)
        backend = _PREFIX_TO_BACKEND.get(prefix)
        if backend is None:
            raise InvalidCorReferenceError("Unknown CoR storage prefix.")
        return StoredRef(backend=backend, key=key)

    if allow_legacy_bare_fs is None:
        allow_legacy_bare_fs = bool(
            getattr(settings, "PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS", False)
        )
    if not allow_legacy_bare_fs:
        raise InvalidCorReferenceError(
            "Bare legacy CoR references are not enabled."
        )
    return StoredRef(
        backend=COR_BACKEND_FILESYSTEM,
        key=raw_ref,
        is_legacy_bare=True,
    )


def _paths_overlap(first, second):
    first = Path(first).resolve(strict=False)
    second = Path(second).resolve(strict=False)
    if os.name == "nt":
        if os.path.normcase(first.anchor) != os.path.normcase(second.anchor):
            return False
    elif first.anchor != second.anchor:
        return False

    first_parts = first.parts[1:]
    second_parts = second.parts[1:]
    common_length = min(len(first_parts), len(second_parts))
    for index in range(common_length):
        first_part = first_parts[index]
        second_part = second_parts[index]
        if first_part == second_part:
            continue
        if first_part.casefold() != second_part.casefold():
            return False

        parent = Path(first.anchor).joinpath(*first_parts[:index])
        try:
            case_sensitive = _filesystem_is_case_sensitive(parent)
        except OSError as error:
            raise ImproperlyConfigured(
                "Unable to determine filesystem case sensitivity for private "
                "CoR storage path checks."
            ) from error
        if case_sensitive:
            return False

    return True


def _filesystem_is_case_sensitive(path):
    directory = Path(path)
    while True:
        try:
            mode = directory.stat().st_mode
        except FileNotFoundError:
            parent = directory.parent
            if parent == directory:
                raise OSError("No existing ancestor is available for probing.")
            directory = parent
            continue
        if stat.S_ISDIR(mode):
            break
        parent = directory.parent
        if parent == directory:
            raise OSError("No existing directory is available for probing.")
        directory = parent

    with os.scandir(directory) as entries:
        for entry in entries:
            if not entry.name.isascii():
                continue
            alternative_name = entry.name.swapcase()
            if alternative_name == entry.name:
                continue
            alternative_path = directory / alternative_name
            try:
                alternative_stat = os.lstat(alternative_path)
            except FileNotFoundError:
                return True
            entry_stat = os.lstat(entry.path)
            return (entry_stat.st_dev, entry_stat.st_ino) != (
                alternative_stat.st_dev,
                alternative_stat.st_ino,
            )

    descriptor, probe_name = tempfile.mkstemp(
        prefix=".cor-case-sensitivity-",
        dir=directory,
    )
    os.close(descriptor)
    probe_path = Path(probe_name)
    alternative_path = probe_path.with_name(probe_path.name.swapcase())
    try:
        try:
            alternative_stat = os.lstat(alternative_path)
        except FileNotFoundError:
            return True
        probe_stat = os.lstat(probe_path)
        return (probe_stat.st_dev, probe_stat.st_ino) != (
            alternative_stat.st_dev,
            alternative_stat.st_ino,
        )
    finally:
        os.unlink(probe_path)


def _filesystem_path_exists(storage, name):
    try:
        os.lstat(storage.path(name))
    except FileNotFoundError:
        return False
    return True


def _allocate_uuid_name(storage, name, max_length=None):
    """Choose a bounded, canonical UUID PDF name and preserve an unused pin."""
    effective_max_length = MAX_COR_KEY_LENGTH
    if max_length is not None:
        effective_max_length = min(max_length, effective_max_length)
    if effective_max_length < 36:
        raise SuspiciousFileOperation(
            "Storage cannot create a UUID filename within the configured "
            "maximum length."
        )

    if isinstance(name, str) and _UUID_PDF_RE.fullmatch(name):
        if len(name) > effective_max_length:
            raise SuspiciousFileOperation(
                "Storage cannot use a filename exceeding the configured "
                "maximum length."
            )
        if not storage.exists(name):
            return name

    for _ in range(MAX_UUID_NAME_ATTEMPTS):
        candidate = f"{uuid.uuid4().hex}.pdf"
        if len(candidate) > effective_max_length:
            raise SuspiciousFileOperation(
                "Storage cannot create a UUID filename within the configured "
                "maximum length."
            )
        if not storage.exists(candidate):
            return candidate

    raise SuspiciousFileOperation(
        "Storage could not allocate a unique UUID filename."
    )


class PrivateCorStorage(FileSystemStorage):
    """Filesystem storage that cannot create public URLs for CoR files."""

    def __init__(self, location=None, **kwargs):
        location = location or getattr(
            settings,
            "PRIVATE_COR_STORAGE_ROOT",
            None,
        )
        if not location:
            raise ImproperlyConfigured(
                "PRIVATE_COR_STORAGE_ROOT is required for filesystem CoR storage."
            )
        location = Path(location).resolve()
        kwargs["directory_permissions_mode"] = 0o700
        kwargs["file_permissions_mode"] = 0o600

        public_roots = [("BASE_DIR", settings.BASE_DIR)]
        for setting_name in ("MEDIA_ROOT", "STATIC_ROOT"):
            root = getattr(settings, setting_name, None)
            if root:
                public_roots.append((setting_name, root))

        for entry in getattr(settings, "STATICFILES_DIRS", ()):
            root = entry[1] if isinstance(entry, tuple) else entry
            public_roots.append(("STATICFILES_DIRS", root))

        for setting_name, public_root in public_roots:
            if _paths_overlap(location, public_root):
                raise ImproperlyConfigured(
                    "PRIVATE_COR_STORAGE_ROOT must not overlap "
                    f"{setting_name}."
                )

        kwargs["base_url"] = ""
        super().__init__(location=location, **kwargs)

    def get_available_name(self, name, max_length=None):
        return _allocate_uuid_name(self, name, max_length)

    def exists(self, name):
        return _filesystem_path_exists(self, name)

    def url(self, name):
        raise ValueError("Private CoR files do not have public URLs.")


class SupabaseCorStorage(S3Storage):
    """
    Private Supabase S3 storage for Certificates of Registration.

    Files are accessed through authorized server-side views.
    Public and signed URLs are deliberately disabled.
    """

    cor_backend = COR_BACKEND_SUPABASE_S3

    def __init__(self):
        bucket_name = (getattr(settings, "SUPABASE_COR_BUCKET", "") or "").strip()
        endpoint_url = (
            getattr(settings, "SUPABASE_S3_ENDPOINT", "") or ""
        ).strip()
        region_name = (getattr(settings, "SUPABASE_S3_REGION", "") or "").strip()
        access_key = (
            getattr(settings, "SUPABASE_S3_ACCESS_KEY_ID", "") or ""
        ).strip()
        secret_key = (
            getattr(settings, "SUPABASE_S3_SECRET_ACCESS_KEY", "") or ""
        ).strip()
        required = (
            ("SUPABASE_COR_BUCKET", bucket_name),
            ("SUPABASE_S3_ENDPOINT", endpoint_url),
            ("SUPABASE_S3_REGION", region_name),
            ("SUPABASE_S3_ACCESS_KEY_ID", access_key),
            ("SUPABASE_S3_SECRET_ACCESS_KEY", secret_key),
        )
        missing = [name for name, value in required if not value]
        if missing:
            raise ImproperlyConfigured(
                "Supabase CoR storage requires: " + ", ".join(missing)
            )
        endpoint_url = validate_supabase_s3_endpoint(
            getattr(settings, "SUPABASE_S3_ENDPOINT", "")
        )

        connect_timeout = getattr(
            settings,
            "SUPABASE_S3_CONNECT_TIMEOUT",
            DEFAULT_S3_CONNECT_TIMEOUT,
        )
        read_timeout = getattr(
            settings,
            "SUPABASE_S3_READ_TIMEOUT",
            DEFAULT_S3_READ_TIMEOUT,
        )
        total_max_attempts = getattr(
            settings,
            "SUPABASE_S3_MAX_ATTEMPTS",
            DEFAULT_S3_MAX_ATTEMPTS,
        )
        download_attempts = getattr(
            settings,
            "SUPABASE_S3_DOWNLOAD_ATTEMPTS",
            DEFAULT_S3_DOWNLOAD_ATTEMPTS,
        )
        client_config = BotocoreConfig(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
            retries={
                "total_max_attempts": total_max_attempts,
                "mode": "standard",
            },
        )
        transfer_config = TransferConfig(
            num_download_attempts=download_attempts,
            use_threads=False,
        )

        super().__init__(
            bucket_name=bucket_name,
            access_key=access_key,
            secret_key=secret_key,
            endpoint_url=endpoint_url,
            region_name=region_name,
            signature_version="s3v4",
            addressing_style="path",
            client_config=client_config,
            transfer_config=transfer_config,
            default_acl=None,
            file_overwrite=False,
            querystring_auth=False,
            custom_domain=None,
            location="",
            object_parameters={
                "ContentType": "application/pdf",
                "CacheControl": "private, no-store",
            },
        )

    def get_available_name(self, name, max_length=None):
        return _allocate_uuid_name(self, name, max_length)

    def exists(self, name):
        try:
            self.connection.meta.client.head_object(
                Bucket=self.bucket_name,
                Key=self._normalize_name(name),
            )
        except ClientError as error:
            if _is_confirmed_s3_missing_error(error):
                return False
            raise
        return True

    def url(self, name, parameters=None, expire=None, http_method=None):
        raise ValueError(
            "Private CoR files do not have public or signed URLs."
        )


def get_cor_storage_for_backend(backend):
    """Instantiate private CoR storage for an explicit backend identifier."""
    if backend == COR_BACKEND_FILESYSTEM:
        return PrivateCorStorage()
    if backend == COR_BACKEND_SUPABASE_S3:
        return SupabaseCorStorage()
    raise ImproperlyConfigured(
        f"Unsupported private CoR storage backend: {backend}"
    )


def get_cor_storage():
    """Return the configured write backend for new CoR uploads."""
    backend = getattr(settings, "PRIVATE_COR_STORAGE_BACKEND", None)
    if not backend:
        raise ImproperlyConfigured(
            "PRIVATE_COR_STORAGE_BACKEND must be configured."
        )
    return get_cor_storage_for_backend(backend)


def resolve_cor_storage(raw_ref, *, allow_legacy_bare_fs=None):
    """Parse a CoR reference and return it with its matching storage backend."""
    ref = parse_cor_ref(raw_ref, allow_legacy_bare_fs=allow_legacy_bare_fs)
    return ref, get_cor_storage_for_backend(ref.backend)


def _infer_storage_backend(storage):
    explicit_backend = getattr(storage, "cor_backend", None)
    filesystem_backend = isinstance(storage, FileSystemStorage)
    s3_backend = isinstance(storage, S3Storage)
    if filesystem_backend and s3_backend:
        return None
    if filesystem_backend:
        inferred_backend = COR_BACKEND_FILESYSTEM
    elif s3_backend:
        inferred_backend = COR_BACKEND_SUPABASE_S3
    else:
        inferred_backend = None
    if explicit_backend is not None:
        if explicit_backend not in _BACKEND_TO_PREFIX:
            return None
        if inferred_backend is not None and explicit_backend != inferred_backend:
            return None
        return explicit_backend
    return inferred_backend


def _validate_injected_storage_backend(storage, expected_backend):
    if _infer_storage_backend(storage) != expected_backend:
        raise InvalidCorReferenceError(
            "Injected storage backend does not match CoR reference backend."
        )


def save_cor(upload, *, storage=None):
    """Save an upload under a pinned UUID name and return its qualified ref."""
    if storage is None:
        storage = get_cor_storage()
    backend = _infer_storage_backend(storage)
    if backend is None:
        raise CorUploadError(
            "The configured storage does not identify a supported CoR backend."
        )

    expected_name = storage.get_available_name(
        getattr(upload, "name", "cor.pdf"),
        max_length=MAX_COR_KEY_LENGTH,
    )
    if not isinstance(expected_name, str) or not _UUID_PDF_RE.fullmatch(
        expected_name
    ):
        raise CorUploadError("Storage generated an invalid CoR object name.")
    expected_ref = encode_cor_ref(backend, expected_name)

    if hasattr(upload, "seek"):
        upload.seek(0)

    try:
        stored_name = storage.save(
            expected_name,
            upload,
            max_length=MAX_COR_KEY_LENGTH,
        )
    except Exception:
        _compensate_failed_upload(expected_ref, storage=storage)
        raise

    if stored_name != expected_name:
        if isinstance(stored_name, str) and _UUID_PDF_RE.fullmatch(stored_name):
            unexpected_ref = encode_cor_ref(backend, stored_name)
            _compensate_failed_upload(unexpected_ref, storage=storage)
        raise CorUploadError(
            "Storage returned a CoR object name different from the pinned name."
        )

    return expected_ref


def _compensate_failed_upload(cor_ref, *, storage):
    """Best-effort cleanup of only the exact reference associated with a save."""
    try:
        delete_cor(cor_ref, storage=storage)
    except Exception as error:
        logger.error(
            "Compensating CoR cleanup failed (exception type %s).",
            type(error).__name__,
        )


def _is_confirmed_s3_missing_error(error):
    if not isinstance(error, ClientError):
        return False
    response = getattr(error, "response", None) or {}
    metadata = response.get("ResponseMetadata", {})
    status_code = metadata.get("HTTPStatusCode")
    error_code = (response.get("Error") or {}).get("Code")
    if error_code in {"AccessDenied", "NoSuchBucket"}:
        return False
    if status_code in (404, "404"):
        return True
    return error_code in {"404", "NoSuchKey", "NotFound"} and status_code in (
        None,
        404,
        "404",
    )


def read_cor_to_spool(
    raw_ref,
    *,
    storage=None,
    max_size=MAX_COR_FILE_SIZE,
    spool_max_size=COR_DOWNLOAD_SPOOL_MEMORY_LIMIT,
):
    """Read a private CoR into a rewound spool before an HTTP response starts."""
    ref = parse_cor_ref(raw_ref)
    if storage is None:
        storage = get_cor_storage_for_backend(ref.backend)
    else:
        _validate_injected_storage_backend(storage, ref.backend)

    effective_max_size = min(max_size, MAX_COR_FILE_SIZE)
    spool = tempfile.SpooledTemporaryFile(
        max_size=spool_max_size,
        mode="w+b",
    )
    try:
        try:
            document = storage.open(ref.key, "rb")
        except FileNotFoundError:
            raise
        except ClientError as error:
            if (
                ref.backend == COR_BACKEND_SUPABASE_S3
                and _is_confirmed_s3_missing_error(error)
            ):
                raise FileNotFoundError("CoR object was not found.") from error
            raise

        total_bytes = 0
        with document:
            chunk_iter = (
                document.chunks(COR_DOWNLOAD_CHUNK_SIZE)
                if hasattr(document, "chunks")
                else iter(
                    lambda: document.read(COR_DOWNLOAD_CHUNK_SIZE),
                    b"",
                )
            )
            for chunk in chunk_iter:
                if not chunk:
                    continue
                total_bytes += len(chunk)
                if total_bytes > effective_max_size:
                    raise CorOversizedError(
                        "Stored CoR object exceeds the maximum allowed size."
                    )
                spool.write(chunk)
        spool.seek(0)
        return spool
    except Exception as error:
        spool.close()
        if isinstance(error, FileNotFoundError):
            raise
        if (
            ref.backend == COR_BACKEND_SUPABASE_S3
            and _is_confirmed_s3_missing_error(error)
        ):
            raise FileNotFoundError("CoR object was not found.") from error
        raise


def delete_cor(file_name, *, storage=None):
    """Delete a CoR file, confirming absence before reporting success.

    A failed attempt raises ``CorDeletionError`` and does not change any
    database reference. The caller can retain the filename and retry later.
    """
    operation = "validating the reference"
    try:
        ref = parse_cor_ref(file_name)
        operation = "initializing storage"
        if storage is None:
            storage = get_cor_storage_for_backend(ref.backend)
        else:
            _validate_injected_storage_backend(storage, ref.backend)
    except Exception as error:
        logger.error(
            "CoR cleanup failed while %s (exception type %s).",
            operation,
            type(error).__name__,
        )
        raise CorDeletionError(
            "CoR cleanup could not be verified; retain the file reference "
            "and retry."
        ) from error

    operation = "checking file existence"
    try:
        if not _storage_file_exists(storage, ref.key):
            return CorDeletionResult.ALREADY_ABSENT
        operation = "deleting the file"
        try:
            storage.delete(ref.key)
        except FileNotFoundError:
            operation = "verifying file absence"
            if not _storage_file_exists(storage, ref.key):
                return CorDeletionResult.ALREADY_ABSENT
            raise
        except ClientError as error:
            if (
                ref.backend == COR_BACKEND_SUPABASE_S3
                and _is_confirmed_s3_missing_error(error)
            ):
                operation = "verifying file absence"
                if not _storage_file_exists(storage, ref.key):
                    return CorDeletionResult.ALREADY_ABSENT
            raise

        operation = "verifying file absence"
        if _storage_file_exists(storage, ref.key):
            raise OSError("Storage still reports the file as present.")
    except Exception as error:
        logger.error(
            "CoR cleanup failed while %s using %s (exception type %s).",
            operation,
            type(storage).__name__,
            type(error).__name__,
        )
        raise CorDeletionError(
            "CoR cleanup could not be verified; retain the file reference "
            "and retry."
        ) from error

    return CorDeletionResult.DELETED


def _storage_file_exists(storage, name):
    if isinstance(storage, FileSystemStorage):
        return _filesystem_path_exists(storage, name)
    return storage.exists(name)
