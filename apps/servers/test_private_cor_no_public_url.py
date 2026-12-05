"""Residual Issue #44 check: private CoR backends never expose public URLs."""

import tempfile
from pathlib import Path

from django.test import SimpleTestCase, override_settings

from apps.servers.storage import PrivateCorStorage, get_cor_storage


class PrivateCorNoPublicUrlTests(SimpleTestCase):
    def test_filesystem_backend_rejects_public_url(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            root = Path(temporary_directory) / "private"
            with override_settings(
                PRIVATE_COR_STORAGE_BACKEND="filesystem",
                PRIVATE_COR_STORAGE_ROOT=root,
                MEDIA_ROOT=Path(temporary_directory) / "media",
                MEDIA_URL="/media/",
                STATIC_ROOT=Path(temporary_directory) / "staticfiles",
                STATICFILES_DIRS=[],
            ):
                storage = get_cor_storage()
                self.assertIsInstance(storage, PrivateCorStorage)
                with self.assertRaises(ValueError):
                    storage.url("registration.pdf")
