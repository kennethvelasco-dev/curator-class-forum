from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.storage_settings import (
    COR_BACKEND_FILESYSTEM,
    COR_BACKEND_SUPABASE_S3,
    build_cor_storage_config,
)


BASE_DIR = Path(__file__).resolve().parents[2]


class CorStorageSettingsValidationTests(SimpleTestCase):
    def supabase_env(self, **overrides):
        env = {
            "PRIVATE_COR_STORAGE_BACKEND": COR_BACKEND_SUPABASE_S3,
            "SUPABASE_COR_BUCKET": "private-cor-bucket",
            "SUPABASE_S3_ENDPOINT": "https://example.supabase.co/storage/v1/s3",
            "SUPABASE_S3_REGION": "ap-southeast-1",
            "SUPABASE_S3_ACCESS_KEY_ID": "super-secret-access-key",
            "SUPABASE_S3_SECRET_ACCESS_KEY": "super-secret-key-value",
        }
        env.update(overrides)
        return env

    def test_valid_filesystem_configuration(self):
        config = build_cor_storage_config(
            {
                "PRIVATE_COR_STORAGE_BACKEND": COR_BACKEND_FILESYSTEM,
                "PRIVATE_COR_STORAGE_ROOT": "/var/curator/private_cor",
            },
            debug=False,
            base_dir=BASE_DIR,
        )

        self.assertEqual(config.backend, COR_BACKEND_FILESYSTEM)
        self.assertEqual(
            config.filesystem_root,
            Path("/var/curator/private_cor").resolve(),
        )
        self.assertFalse(config.allow_legacy_bare_fs_refs)

    def test_filesystem_selected_without_root_fails_in_production(self):
        with self.assertRaisesMessage(
            ImproperlyConfigured,
            "PRIVATE_COR_STORAGE_ROOT must be explicitly configured",
        ):
            build_cor_storage_config(
                {"PRIVATE_COR_STORAGE_BACKEND": COR_BACKEND_FILESYSTEM},
                debug=False,
                base_dir=BASE_DIR,
            )

    def test_valid_supabase_configuration_without_filesystem_root(self):
        config = build_cor_storage_config(
            self.supabase_env(),
            debug=False,
            base_dir=BASE_DIR,
        )

        self.assertEqual(config.backend, COR_BACKEND_SUPABASE_S3)
        self.assertIsNone(config.filesystem_root)
        self.assertEqual(config.supabase_bucket, "private-cor-bucket")
        self.assertEqual(
            config.supabase_endpoint,
            "https://example.supabase.co/storage/v1/s3",
        )
        self.assertEqual(config.supabase_region, "ap-southeast-1")

    def test_supabase_with_legacy_bare_fs_compat_requires_root_in_production(self):
        with self.assertRaisesMessage(
            ImproperlyConfigured,
            "PRIVATE_COR_STORAGE_ROOT",
        ):
            build_cor_storage_config(
                self.supabase_env(PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS="true"),
                debug=False,
                base_dir=BASE_DIR,
            )

    def test_supabase_selected_without_required_credentials_fails(self):
        required_keys = (
            "SUPABASE_COR_BUCKET",
            "SUPABASE_S3_ENDPOINT",
            "SUPABASE_S3_REGION",
            "SUPABASE_S3_ACCESS_KEY_ID",
            "SUPABASE_S3_SECRET_ACCESS_KEY",
        )
        for missing_key in required_keys:
            with self.subTest(missing_key=missing_key):
                env = self.supabase_env(**{missing_key: ""})
                with self.assertRaisesMessage(
                    ImproperlyConfigured,
                    missing_key,
                ):
                    build_cor_storage_config(env, debug=True, base_dir=BASE_DIR)

    def test_invalid_endpoint_urls_fail_without_leaking_endpoint_or_secrets(self):
        invalid_endpoints = (
            "http://example.supabase.co/storage/v1/s3",
            "s3://example.supabase.co/storage/v1/s3",
            "https:///storage/v1/s3",
            "https://user:secretpass@example.supabase.co/storage/v1/s3",
            "https://example.supabase.co:notaport/storage/v1/s3",
            "https://example.supabase.co:99999/storage/v1/s3",
            "https://example.supabase.co:0/storage/v1/s3",
            "https://example.supabase.co/storage/v1/s3?foo=bar",
            "https://example.supabase.co/storage/v1/s3?",
            "https://example.supabase.co/storage/v1/s3#frag",
            "https://example.supabase.co/storage/v1/s3#",
            "https://example.supabase.co/storage/v1/s3\n",
        )
        for endpoint in invalid_endpoints:
            with self.subTest(endpoint=endpoint):
                env = self.supabase_env(SUPABASE_S3_ENDPOINT=endpoint)
                with self.assertRaises(ImproperlyConfigured) as raised:
                    build_cor_storage_config(env, debug=False, base_dir=BASE_DIR)

                message = str(raised.exception)
                self.assertNotIn(endpoint.strip(), message)
                self.assertNotIn("example.supabase.co", message)
                self.assertNotIn("secretpass", message)
                self.assertNotIn("super-secret-access-key", message)
                self.assertNotIn("super-secret-key-value", message)

    def test_invalid_backend_and_timeout_bounds_fail(self):
        with self.assertRaises(ImproperlyConfigured):
            build_cor_storage_config(
                {"PRIVATE_COR_STORAGE_BACKEND": "gcs"},
                debug=True,
                base_dir=BASE_DIR,
            )

        with self.assertRaises(ImproperlyConfigured):
            build_cor_storage_config(
                self.supabase_env(SUPABASE_S3_READ_TIMEOUT="999"),
                debug=True,
                base_dir=BASE_DIR,
            )

        with self.assertRaises(ImproperlyConfigured):
            build_cor_storage_config(
                self.supabase_env(SUPABASE_S3_MAX_ATTEMPTS="0"),
                debug=True,
                base_dir=BASE_DIR,
            )
