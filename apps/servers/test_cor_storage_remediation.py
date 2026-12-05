import io
import logging
from pathlib import Path
import re
import tempfile
from unittest.mock import MagicMock, patch
import uuid

from botocore.exceptions import ClientError, ReadTimeoutError
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured, SuspiciousFileOperation
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from pypdf import PdfWriter

from apps.servers.models import (
    JoinRequest,
    Membership,
    MembershipRole,
    MembershipStatus,
    RequestStatus,
    Server,
    ServerRequest,
)
from apps.servers.storage import (
    CorDeletionError,
    CorDeletionResult,
    CorOversizedError,
    CorUploadError,
    InvalidCorReferenceError,
    MAX_UUID_NAME_ATTEMPTS,
    PrivateCorStorage,
    SupabaseCorStorage,
    delete_cor,
    encode_cor_ref,
    get_cor_storage,
    parse_cor_ref,
    read_cor_to_spool,
    resolve_cor_storage,
    save_cor,
)
from apps.servers.validators import MAX_COR_FILE_SIZE


User = get_user_model()
UUID_PDF_RE = re.compile(r"^[0-9a-f]{32}\.pdf$")


def make_pdf_bytes():
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


VALID_PDF = make_pdf_bytes()


def make_upload(name="registration.pdf", content=VALID_PDF):
    return SimpleUploadedFile(
        name,
        content,
        content_type="application/pdf",
    )


def make_client_error(status_code, code):
    return ClientError(
        {
            "Error": {"Code": code, "Message": "Storage error detail"},
            "ResponseMetadata": {"HTTPStatusCode": status_code},
        },
        "TestOperation",
    )


class InMemoryS3StorageDouble(SupabaseCorStorage):
    """Test double preserving SupabaseCorStorage config/validation without network."""

    def __init__(self, *, objects=None):
        super().__init__()
        self._objects = objects if objects is not None else {}
        self.deleted_keys = []
        self.exists_calls = []

    def exists(self, name):
        self.exists_calls.append(name)
        return name in self._objects

    def _save(self, name, content):
        if hasattr(content, "seek"):
            content.seek(0)
        self._objects[name] = content.read()
        return name

    def _open(self, name, mode="rb"):
        if name not in self._objects:
            raise FileNotFoundError(f"Missing {name}")
        return io.BytesIO(self._objects[name])

    def delete(self, name):
        self.deleted_keys.append(name)
        self._objects.pop(name, None)


class StorageReferenceRoutingTests(SimpleTestCase):
    def setUp(self):
        self.fs_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.fs_dir.cleanup)

    def _s3_settings(self, **extra):
        defaults = {
            "PRIVATE_COR_STORAGE_ROOT": self.fs_dir.name,
            "PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS": False,
            "SUPABASE_COR_BUCKET": "private-cor-bucket",
            "SUPABASE_S3_ENDPOINT": "https://example.supabase.co/storage/v1/s3",
            "SUPABASE_S3_REGION": "ap-southeast-1",
            "SUPABASE_S3_ACCESS_KEY_ID": "test-access-key-secret",
            "SUPABASE_S3_SECRET_ACCESS_KEY": "test-secret-key-value",
        }
        defaults.update(extra)
        return defaults

    def test_prefixed_references_route_independently_of_write_backend(self):
        key = f"{uuid.uuid4().hex}.pdf"
        fs_ref = f"fs:{key}"
        s3_ref = f"s3:{key}"

        for write_backend in ("filesystem", "supabase_s3"):
            with self.subTest(write_backend=write_backend):
                with override_settings(
                    **self._s3_settings(
                        PRIVATE_COR_STORAGE_BACKEND=write_backend
                    )
                ):
                    parsed_fs, fs_storage = resolve_cor_storage(fs_ref)
                    parsed_s3, s3_storage = resolve_cor_storage(s3_ref)

                    self.assertEqual(parsed_fs.backend, "filesystem")
                    self.assertEqual(parsed_fs.key, key)
                    self.assertIsInstance(fs_storage, PrivateCorStorage)

                    self.assertEqual(parsed_s3.backend, "supabase_s3")
                    self.assertEqual(parsed_s3.key, key)
                    self.assertIsInstance(s3_storage, SupabaseCorStorage)

    def test_bare_legacy_reference_requires_explicit_compatibility_flag(self):
        bare_key = f"{uuid.uuid4().hex}.pdf"

        with override_settings(
            **self._s3_settings(PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS=False)
        ):
            with self.assertRaises(InvalidCorReferenceError):
                parse_cor_ref(bare_key)

        with override_settings(
            **self._s3_settings(
                PRIVATE_COR_STORAGE_BACKEND="supabase_s3",
                PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS=True,
            )
        ):
            parsed, storage = resolve_cor_storage(bare_key)
            self.assertEqual(parsed.backend, "filesystem")
            self.assertTrue(parsed.is_legacy_bare)
            self.assertIsInstance(storage, PrivateCorStorage)

        # Even with legacy compatibility enabled, non-UUID or path-like bare refs fail.
        with override_settings(
            **self._s3_settings(PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS=True)
        ):
            for invalid_bare in ("cor.pdf", "private/cor.pdf", f"../{bare_key}"):
                with self.subTest(invalid_bare=invalid_bare):
                    with self.assertRaises(InvalidCorReferenceError):
                        parse_cor_ref(invalid_bare)

    def test_malformed_unknown_prefix_and_traversal_references_fail(self):
        valid_hex = uuid.uuid4().hex
        bad_refs = (
            "",
            "   ",
            None,
            f"gcs:{valid_hex}.pdf",
            f"FS:{valid_hex}.pdf",
            f"http:{valid_hex}.pdf",
            f":{valid_hex}.pdf",
            f"fs:../{valid_hex}.pdf",
            f"fs:subdir/{valid_hex}.pdf",
            f"s3:subdir\\{valid_hex}.pdf",
            f"s3:{valid_hex}.pdf?x=1",
            f"s3:{valid_hex}.pdf#frag",
            f"https://example.supabase.co/{valid_hex}.pdf",
            "fs:notauuid.pdf",
            f"s3:{valid_hex}.txt",
            f"s3:{valid_hex}.PDF",
            f"fs:{valid_hex}.pdf\n",
            "fs:" + ("a" * 260) + ".pdf",
        )
        for bad_ref in bad_refs:
            with self.subTest(bad_ref=bad_ref):
                with self.assertRaises(InvalidCorReferenceError):
                    parse_cor_ref(bad_ref)

    def test_missing_backend_config_raises_operational_error_not_absence(self):
        s3_ref = f"s3:{uuid.uuid4().hex}.pdf"
        fs_ref = f"fs:{uuid.uuid4().hex}.pdf"

        with override_settings(
            PRIVATE_COR_STORAGE_BACKEND="filesystem",
            PRIVATE_COR_STORAGE_ROOT=self.fs_dir.name,
            SUPABASE_COR_BUCKET="",
            SUPABASE_S3_ENDPOINT="",
            SUPABASE_S3_REGION="",
            SUPABASE_S3_ACCESS_KEY_ID="",
            SUPABASE_S3_SECRET_ACCESS_KEY="",
        ):
            with self.assertRaises(ImproperlyConfigured):
                resolve_cor_storage(s3_ref)
            with self.assertRaises(CorDeletionError) as raised:
                delete_cor(s3_ref)
            self.assertIsInstance(raised.exception.__cause__, ImproperlyConfigured)

        with override_settings(
            **self._s3_settings(
                PRIVATE_COR_STORAGE_BACKEND="supabase_s3",
                PRIVATE_COR_STORAGE_ROOT=None,
            )
        ):
            with self.assertRaises(ImproperlyConfigured):
                resolve_cor_storage(fs_ref)
            with self.assertRaises(CorDeletionError) as raised:
                delete_cor(fs_ref)
            self.assertIsInstance(raised.exception.__cause__, ImproperlyConfigured)

    def test_injected_storage_cannot_cross_backends_during_delete(self):
        fs_storage = PrivateCorStorage(location=self.fs_dir.name)
        s3_ref = f"s3:{uuid.uuid4().hex}.pdf"

        with self.assertLogs("apps.servers.storage", level=logging.ERROR):
            with self.assertRaises(CorDeletionError) as raised:
                delete_cor(s3_ref, storage=fs_storage)
        self.assertIsInstance(
            raised.exception.__cause__, InvalidCorReferenceError
        )

        with override_settings(**self._s3_settings()):
            s3_storage = SupabaseCorStorage()
            fs_ref = f"fs:{uuid.uuid4().hex}.pdf"
            with self.assertLogs("apps.servers.storage", level=logging.ERROR):
                with self.assertRaises(CorDeletionError) as raised:
                    delete_cor(fs_ref, storage=s3_storage)
            self.assertIsInstance(
                raised.exception.__cause__, InvalidCorReferenceError
            )


@override_settings(
    PRIVATE_COR_STORAGE_BACKEND="supabase_s3",
    SUPABASE_COR_BUCKET="private-cor-bucket",
    SUPABASE_S3_ENDPOINT="https://example.supabase.co/storage/v1/s3",
    SUPABASE_S3_REGION="ap-southeast-1",
    SUPABASE_S3_ACCESS_KEY_ID="test-access-key-secret",
    SUPABASE_S3_SECRET_ACCESS_KEY="test-secret-key-value",
    SUPABASE_S3_CONNECT_TIMEOUT=4,
    SUPABASE_S3_READ_TIMEOUT=7,
    SUPABASE_S3_MAX_ATTEMPTS=2,
    SUPABASE_S3_DOWNLOAD_ATTEMPTS=1,
)
class SupabaseHardeningAndDeletionTests(SimpleTestCase):
    def test_client_and_transfer_configs_bound_timeouts_and_retries(self):
        storage = SupabaseCorStorage()

        self.assertEqual(storage.client_config.signature_version, "s3v4")
        self.assertEqual(
            storage.client_config.s3, {"addressing_style": "path"}
        )
        self.assertEqual(storage.client_config.connect_timeout, 4)
        self.assertEqual(storage.client_config.read_timeout, 7)
        self.assertEqual(
            storage.client_config.retries,
            {"total_max_attempts": 2, "mode": "standard"},
        )
        self.assertEqual(storage.transfer_config.num_download_attempts, 1)
        self.assertFalse(storage.transfer_config.use_threads)
        self.assertIsNone(storage.default_acl)
        self.assertEqual(
            storage.object_parameters,
            {
                "ContentType": "application/pdf",
                "CacheControl": "private, no-store",
            },
        )
        with self.assertRaises(ValueError):
            storage.url("anything.pdf")

    def test_botocore_loggers_are_locked_at_warning(self):
        from django.conf import settings

        for name in ("botocore", "boto3", "s3transfer"):
            self.assertEqual(settings.LOGGING["loggers"][name]["level"], "WARNING")
            self.assertFalse(settings.LOGGING["loggers"][name]["propagate"])

    def test_s3_open_and_exists_distinguish_404_from_access_denied_and_5xx(self):
        storage = SupabaseCorStorage()
        mock_client = MagicMock()
        mock_client.head_object.side_effect = make_client_error(404, "404")

        with patch.object(
            type(storage),
            "connection",
            new=property(lambda self: MagicMock(meta=MagicMock(client=mock_client))),
        ):
            self.assertFalse(storage.exists("missing.pdf"))

        mock_client.head_object.side_effect = make_client_error(
            403, "AccessDenied"
        )
        with patch.object(
            type(storage),
            "connection",
            new=property(lambda self: MagicMock(meta=MagicMock(client=mock_client))),
        ):
            with self.assertRaises(ClientError):
                storage.exists("denied.pdf")

        with patch(
            "storages.backends.s3.S3File",
            side_effect=make_client_error(404, "NoSuchKey"),
        ):
            with self.assertRaises(FileNotFoundError):
                storage.open("missing.pdf", "rb")

        for status, code in ((403, "AccessDenied"), (503, "ServiceUnavailable")):
            with self.subTest(status=status):
                with patch(
                    "storages.backends.s3.S3File",
                    side_effect=make_client_error(status, code),
                ):
                    with self.assertRaises(ClientError):
                        storage.open("error.pdf", "rb")

    def test_s3_deletion_outcomes_and_error_classification(self):
        storage = InMemoryS3StorageDouble()
        key = f"{uuid.uuid4().hex}.pdf"
        storage._objects[key] = VALID_PDF
        ref = encode_cor_ref("supabase_s3", key)

        self.assertEqual(
            delete_cor(ref, storage=storage), CorDeletionResult.DELETED
        )
        self.assertEqual(
            delete_cor(ref, storage=storage), CorDeletionResult.ALREADY_ABSENT
        )

        # Outages / AccessDenied / verification failures raise CorDeletionError.
        for error in (
            make_client_error(403, "AccessDenied"),
            ReadTimeoutError(endpoint_url="https://example.supabase.co/storage/v1/s3"),
            make_client_error(500, "InternalError"),
        ):
            with self.subTest(error=type(error).__name__):
                with patch.object(storage, "exists", side_effect=error):
                    with self.assertLogs("apps.servers.storage", level=logging.ERROR) as logs:
                        with self.assertRaises(CorDeletionError):
                            delete_cor(ref, storage=storage)
                    self.assertNotIn(key, "\n".join(logs.output))
                    self.assertNotIn("example.supabase.co", "\n".join(logs.output))

        # Verification failure (object remains present after delete).
        storage._objects[key] = VALID_PDF
        with patch.object(storage, "delete", return_value=None):
            with self.assertLogs("apps.servers.storage", level=logging.ERROR):
                with self.assertRaises(CorDeletionError):
                    delete_cor(ref, storage=storage)


class UuidGenerationAndIdempotenceTests(SimpleTestCase):
    def setUp(self):
        self.fs_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.fs_dir.cleanup)

    def _assert_uuid_generation_contract(self, storage):
        generated = [
            storage.get_available_name("Student-CoR.PDF") for _ in range(100)
        ]
        self.assertEqual(len(set(generated)), 100)
        for name in generated:
            self.assertRegex(name, UUID_PDF_RE)
            self.assertTrue(name.endswith(".pdf"))

        # Idempotent when given an unused UUID-form name.
        pinned = generated[0]
        with patch.object(storage, "exists", return_value=False):
            self.assertEqual(storage.get_available_name(pinned), pinned)

            saved = storage.save(pinned, make_upload())
            self.assertEqual(saved, pinned)

        # Collision regenerates safely when the pinned name already exists.
        with patch.object(storage, "exists", side_effect=[True, True, False]):
            regenerated = storage.get_available_name(pinned)
            self.assertNotEqual(regenerated, pinned)
            self.assertRegex(regenerated, UUID_PDF_RE)

        # Bounded attempts prevent infinite collision loops.
        with patch.object(storage, "exists", return_value=True):
            with self.assertRaises(SuspiciousFileOperation):
                storage.get_available_name("cor.pdf")

    def test_filesystem_uuid_generation_uniqueness_and_idempotence(self):
        storage = PrivateCorStorage(location=self.fs_dir.name)
        self._assert_uuid_generation_contract(storage)

    @override_settings(
        PRIVATE_COR_STORAGE_BACKEND="supabase_s3",
        SUPABASE_COR_BUCKET="private-cor-bucket",
        SUPABASE_S3_ENDPOINT="https://example.supabase.co/storage/v1/s3",
        SUPABASE_S3_REGION="ap-southeast-1",
        SUPABASE_S3_ACCESS_KEY_ID="test-access-key-secret",
        SUPABASE_S3_SECRET_ACCESS_KEY="test-secret-key-value",
    )
    def test_supabase_uuid_generation_uniqueness_and_idempotence(self):
        storage = InMemoryS3StorageDouble()
        self._assert_uuid_generation_contract(storage)


class UploadPinningAndFailureInjectionTests(TestCase):
    def setUp(self):
        self.fs_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.fs_dir.cleanup)
        self.user = User.objects.create_user(
            email="student@example.com",
            password="StrongPass8",
            full_name="Test Student",
            is_email_verified=True,
        )
        self.server = Server.objects.create(name="Class A", slug="class-a")

    @override_settings(
        PRIVATE_COR_STORAGE_BACKEND="supabase_s3",
        SUPABASE_COR_BUCKET="private-cor-bucket",
        SUPABASE_S3_ENDPOINT="https://example.supabase.co/storage/v1/s3",
        SUPABASE_S3_REGION="ap-southeast-1",
        SUPABASE_S3_ACCESS_KEY_ID="test-access-key-secret",
        SUPABASE_S3_SECRET_ACCESS_KEY="test-secret-key-value",
    )
    def test_save_cor_pins_key_and_compensates_ambiguous_upload_failure(self):
        storage = InMemoryS3StorageDouble()
        upload = make_upload()
        ref = save_cor(upload, storage=storage)
        self.assertTrue(ref.startswith("s3:"))
        self.assertEqual(len(storage._objects), 1)

        # No bucket listing or broad deletion occurs.
        self.assertEqual(storage.deleted_keys, [])

        # Remote upload succeeds then connection drops (ambiguous exception).
        storage2 = InMemoryS3StorageDouble()

        def upload_then_drop(name, content):
            storage2._objects[name] = content.read()
            raise ReadTimeoutError(
                endpoint_url="https://example.supabase.co/storage/v1/s3"
            )

        with patch.object(storage2, "_save", side_effect=upload_then_drop):
            with self.assertRaises(ReadTimeoutError):
                save_cor(make_upload(), storage=storage2)

        # Exact pinned key was compensated and removed; no orphan left.
        self.assertEqual(len(storage2.deleted_keys), 1)
        self.assertEqual(storage2._objects, {})

    def test_save_cor_failure_before_object_creation_skips_delete(self):
        storage = PrivateCorStorage(location=self.fs_dir.name)
        with (
            patch.object(
                storage, "get_available_name", side_effect=OSError("disk issue")
            ),
            patch("apps.servers.storage.delete_cor") as delete_mock,
        ):
            with self.assertRaises(OSError):
                save_cor(make_upload(), storage=storage)
        delete_mock.assert_not_called()

    def test_save_cor_mismatch_cleans_only_actual_returned_key(self):
        storage = PrivateCorStorage(location=self.fs_dir.name)
        pinned_key = f"{uuid.uuid4().hex}.pdf"
        other_key = f"{uuid.uuid4().hex}.pdf"
        unrelated_key = f"{uuid.uuid4().hex}.pdf"
        storage.save(unrelated_key, make_upload())

        def save_under_different_key(name, content, max_length=None):
            return storage._save(other_key, content)

        with (
            patch.object(storage, "get_available_name", return_value=pinned_key),
            patch.object(
                storage, "save", side_effect=save_under_different_key
            ),
        ):
            with self.assertRaises(CorUploadError):
                save_cor(make_upload(), storage=storage)

        self.assertFalse(storage.exists(other_key))
        self.assertTrue(storage.exists(unrelated_key))

    @override_settings(
        PRIVATE_COR_STORAGE_BACKEND="supabase_s3",
        SUPABASE_COR_BUCKET="private-cor-bucket",
        SUPABASE_S3_ENDPOINT="https://example.supabase.co/storage/v1/s3",
        SUPABASE_S3_REGION="ap-southeast-1",
        SUPABASE_S3_ACCESS_KEY_ID="test-access-key-secret",
        SUPABASE_S3_SECRET_ACCESS_KEY="test-secret-key-value",
    )
    def test_join_request_db_failure_compensates_and_logs_safely(self):
        storage = InMemoryS3StorageDouble()
        self.client.force_login(self.user)

        with self.assertLogs("apps.servers", level=logging.ERROR) as logs:
            with (
                patch(
                    "apps.servers.views.get_cor_storage",
                    return_value=storage,
                ),
                patch(
                    "apps.servers.views.create_join_request",
                    side_effect=IntegrityError("secret db detail"),
                ),
            ):
                response = self.client.post(
                    reverse("servers:join_request"),
                    {
                        "server": str(self.server.pk),
                        "registered_name": self.user.full_name,
                        "student_number": "2024-99999",
                        "subject_entries": "CS 201 - 2-1",
                        "cor_file": make_upload(),
                    },
                )

        self.assertEqual(response.status_code, 503)
        self.assertEqual(storage._objects, {})
        self.assertEqual(len(storage.deleted_keys), 1)
        logged = "\n".join(logs.output)
        self.assertNotIn(storage.deleted_keys[0], logged)
        self.assertNotIn("2024-99999", logged)
        self.assertNotIn("example.supabase.co", logged)
        self.assertNotIn("test-secret-key-value", logged)
        self.assertNotIn("%PDF", logged)


class BufferedDownloadLifecycleTests(TestCase):
    def setUp(self):
        self.fs_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.fs_dir.cleanup)
        self.student = User.objects.create_user(
            email="student@example.com",
            password="StrongPass8",
            full_name="Test Student",
            is_email_verified=True,
        )
        self.admin = User.objects.create_user(
            email="admin@example.com",
            password="StrongPass8",
            full_name="Platform Admin",
            is_staff=True,
            is_email_verified=True,
        )
        self.president = User.objects.create_user(
            email="president@example.com",
            password="StrongPass8",
            full_name="Class President",
            is_email_verified=True,
        )
        self.server = Server.objects.create(name="Class A", slug="class-a")
        Membership.objects.create(
            user=self.president,
            server=self.server,
            role=MembershipRole.PRESIDENT,
            status=MembershipStatus.ACTIVE,
        )

    @override_settings(
        PRIVATE_COR_STORAGE_BACKEND="filesystem",
        PRIVATE_COR_STORAGE_ROOT=None,
        SUPABASE_COR_BUCKET="private-cor-bucket",
        SUPABASE_S3_ENDPOINT="https://example.supabase.co/storage/v1/s3",
        SUPABASE_S3_REGION="ap-southeast-1",
        SUPABASE_S3_ACCESS_KEY_ID="test-access-key-secret",
        SUPABASE_S3_SECRET_ACCESS_KEY="test-secret-key-value",
    )
    def test_authorized_s3_download_works_even_when_write_backend_is_filesystem(self):
        s3_storage = InMemoryS3StorageDouble()
        cor_ref = save_cor(make_upload(), storage=s3_storage)
        req = ServerRequest.objects.create(
            requester=self.student,
            proposed_name="Computer Science",
            cor_file=cor_ref,
        )
        self.client.force_login(self.admin)

        with patch(
            "apps.servers.storage.get_cor_storage_for_backend",
            return_value=s3_storage,
        ):
            response = self.client.get(
                reverse("servers:server_request_cor", args=[req.pk])
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertEqual(
            response["Content-Disposition"],
            'inline; filename="server-request-cor.pdf"',
        )
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(b"".join(response.streaming_content), VALID_PDF)

    def test_join_request_download_failures_map_status_and_close_spool(self):
        with override_settings(PRIVATE_COR_STORAGE_ROOT=self.fs_dir.name):
            cor_ref = save_cor(make_upload())
            join_req = JoinRequest.objects.create(
                user=self.student,
                server=self.server,
                student_number="2024-0001",
                cor_file=cor_ref,
            )
            url = reverse("servers:join_request_cor", args=[join_req.pk])
            self.client.force_login(self.president)

            # Failure mid-read closes spool and returns 503 before response begins.
            created_spools = []
            real_spool_cls = tempfile.SpooledTemporaryFile

            def track_spool(*args, **kwargs):
                spool = real_spool_cls(*args, **kwargs)
                created_spools.append(spool)
                return spool

            class MidStreamFailDoc:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def chunks(self, chunk_size):
                    yield b"%PDF-1.4"
                    raise ReadTimeoutError(
                        endpoint_url="https://example.supabase.co/storage/v1/s3"
                    )

            with (
                patch(
                    "apps.servers.storage.tempfile.SpooledTemporaryFile",
                    side_effect=track_spool,
                ),
                patch.object(
                    PrivateCorStorage,
                    "open",
                    return_value=MidStreamFailDoc(),
                ),
                self.assertLogs("apps.servers.views", level=logging.ERROR) as logs,
            ):
                response = self.client.get(url)

            self.assertEqual(response.status_code, 503)
            self.assertEqual(len(created_spools), 1)
            self.assertTrue(created_spools[0].closed)
            self.assertNotIn("example.supabase.co", "\n".join(logs.output))
            self.assertNotIn(cor_ref, "\n".join(logs.output))

            # Successful response transfers spool ownership to FileResponse.
            created_spools.clear()
            with patch(
                "apps.servers.storage.tempfile.SpooledTemporaryFile",
                side_effect=track_spool,
            ):
                ok_response = self.client.get(url)

            self.assertEqual(ok_response.status_code, 200)
            self.assertEqual(len(created_spools), 1)
            self.assertFalse(created_spools[0].closed)
            self.assertEqual(b"".join(ok_response.streaming_content), VALID_PDF)
            self.assertTrue(created_spools[0].closed)

    def test_read_cor_to_spool_rejects_oversized_and_maps_error_codes(self):
        with override_settings(
            PRIVATE_COR_STORAGE_BACKEND="supabase_s3",
            SUPABASE_COR_BUCKET="private-cor-bucket",
            SUPABASE_S3_ENDPOINT="https://example.supabase.co/storage/v1/s3",
            SUPABASE_S3_REGION="ap-southeast-1",
            SUPABASE_S3_ACCESS_KEY_ID="test-access-key-secret",
            SUPABASE_S3_SECRET_ACCESS_KEY="test-secret-key-value",
        ):
            s3_storage = InMemoryS3StorageDouble()
            key = f"{uuid.uuid4().hex}.pdf"
            ref = encode_cor_ref("supabase_s3", key)

            # Oversized stored object (> 6 MiB)
            s3_storage._objects[key] = b"x" * (MAX_COR_FILE_SIZE + 1)
            with self.assertRaises(CorOversizedError):
                read_cor_to_spool(ref, storage=s3_storage)

            # 404 during body read -> FileNotFoundError (HTTP 404 in view)
            class MissingBodyDoc:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def chunks(self, chunk_size):
                    raise make_client_error(404, "NoSuchKey")

            with patch.object(s3_storage, "open", return_value=MissingBodyDoc()):
                with self.assertRaises(FileNotFoundError):
                    read_cor_to_spool(ref, storage=s3_storage)

            # AccessDenied during body read stays ClientError (HTTP 503 in view)
            class DeniedBodyDoc:
                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def chunks(self, chunk_size):
                    raise make_client_error(403, "AccessDenied")

            with patch.object(s3_storage, "open", return_value=DeniedBodyDoc()):
                with self.assertRaises(ClientError):
                    read_cor_to_spool(ref, storage=s3_storage)

    def test_malformed_cor_ref_and_access_denied_map_to_503_in_view(self):
        with override_settings(PRIVATE_COR_STORAGE_ROOT=self.fs_dir.name):
            bad_req = ServerRequest.objects.create(
                requester=self.student,
                proposed_name="CS",
                cor_file="private/missing.pdf",
            )
            self.client.force_login(self.admin)
            with self.assertLogs("apps.servers.views", level=logging.ERROR):
                resp = self.client.get(
                    reverse("servers:server_request_cor", args=[bad_req.pk])
                )
            self.assertEqual(resp.status_code, 503)

            s3_req = ServerRequest.objects.create(
                requester=self.president,
                proposed_name="IT",
                cor_file=f"s3:{uuid.uuid4().hex}.pdf",
            )
            with (
                patch(
                    "apps.servers.storage.get_cor_storage_for_backend",
                    side_effect=make_client_error(403, "AccessDenied"),
                ),
                self.assertLogs("apps.servers.views", level=logging.ERROR),
            ):
                resp = self.client.get(
                    reverse("servers:server_request_cor", args=[s3_req.pk])
                )
            self.assertEqual(resp.status_code, 503)
