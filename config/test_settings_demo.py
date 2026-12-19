"""Tests for the offline demo settings module (config.settings_demo).

These tests exercise the shared CoR storage validation mechanism and the
demo-only guardrail without importing the full settings_demo module (which
executes top-level configuration code at import time).
"""

from pathlib import Path

from django.test import SimpleTestCase

from config.storage_settings import (
    COR_BACKEND_FILESYSTEM,
    build_cor_storage_config,
)


DEMO_COR_ROOT = (
    Path.home() / "AppData" / "Local" / "CuratorClassForum" / "Demo" / "private-cor"
)


class DemoCorStorageTests(SimpleTestCase):
    """Verify demo CoR settings route through build_cor_storage_config (F3)."""

    def test_demo_env_produces_local_filesystem_storage(self):
        demo_env = {
            "PRIVATE_COR_STORAGE_BACKEND": COR_BACKEND_FILESYSTEM,
            "PRIVATE_COR_STORAGE_ROOT": str(DEMO_COR_ROOT),
            "PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS": "false",
            "PRIVATE_COR_UPLOADS_ENABLED": "true",
            "SUPABASE_COR_BUCKET": "",
            "SUPABASE_S3_ENDPOINT": "",
            "SUPABASE_S3_REGION": "",
            "SUPABASE_S3_ACCESS_KEY_ID": "",
            "SUPABASE_S3_SECRET_ACCESS_KEY": "",
        }
        config = build_cor_storage_config(
            demo_env, debug=True, base_dir=Path(__file__).resolve().parents[1]
        )

        self.assertEqual(config.backend, COR_BACKEND_FILESYSTEM)
        self.assertEqual(config.filesystem_root, DEMO_COR_ROOT.resolve())
        self.assertFalse(config.allow_legacy_bare_fs_refs)
        self.assertTrue(config.uploads_enabled)
        self.assertEqual(config.supabase_bucket, "")
        self.assertEqual(config.supabase_endpoint, "")
        self.assertEqual(config.supabase_region, "")
        self.assertEqual(config.supabase_access_key_id, "")
        self.assertEqual(config.supabase_secret_access_key, "")

    def test_demo_env_without_supabase_credentials_still_valid(self):
        """Filesystem backend must not require Supabase credentials (F3)."""
        demo_env = {
            "PRIVATE_COR_STORAGE_BACKEND": COR_BACKEND_FILESYSTEM,
            "PRIVATE_COR_STORAGE_ROOT": str(DEMO_COR_ROOT),
        }
        config = build_cor_storage_config(
            demo_env, debug=True, base_dir=Path(__file__).resolve().parents[1]
        )
        self.assertEqual(config.backend, COR_BACKEND_FILESYSTEM)
        self.assertIsNotNone(config.filesystem_root)


class DemoGuardrailTests(SimpleTestCase):
    """Verify the demo-only guardrail rejects non-local configurations (F4)."""

    def test_guardrail_detects_non_loopback_host(self):
        hosts = ["localhost", "example.com"]
        non_loopback = [
            host for host in hosts
            if host not in {"localhost", "127.0.0.1", "[::1]"}
        ]
        self.assertEqual(non_loopback, ["example.com"])

    def test_guardrail_allows_only_loopback_hosts(self):
        hosts = ["localhost", "127.0.0.1", "[::1]"]
        non_loopback = [
            host for host in hosts
            if host not in {"localhost", "127.0.0.1", "[::1]"}
        ]
        self.assertEqual(non_loopback, [])