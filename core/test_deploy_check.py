"""Regression test: production deployment system checks (Issue #52).

Runs ``manage.py check --deploy`` in an isolated subprocess so that
``config/settings.py`` evaluates security-related values at import time
under synthetic production environment variables. Real credentials and
``DATABASE_URL`` are never inherited.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

from django.test import SimpleTestCase


# Verified against this repository's settings on 2026-12-11:
# SECURE_HSTS_PRELOAD is intentionally unset (shared-hosting domain).
# Django emits security.W021 as a WARNING when it is missing.
ACCEPTED_WARNINGS = frozenset({"security.W021"})


class DeployCheckTests(SimpleTestCase):
    """Executable acceptance criterion for production deploy checks."""

    def _project_root(self) -> Path:
        return Path(__file__).resolve().parent.parent

    def _base_env(self) -> dict[str, str]:
        """Build a minimal production-like environment for the subprocess.

        Filters out real database and secret-bearing variables so the
        check never connects to external services or uses developer
        credentials.
        """
        blocked_prefixes = (
            "POSTGRES_",
            "TEST_POSTGRES_",
            "SUPABASE_",
            "EMAIL_",
            "DATABASE_",
            "DJANGO_",
            "PRIVATE_COR_",
            "CSRF_",
        )
        blocked_exact = {
            "DATABASE_URL",
            "SECRET_KEY",
            "DJANGO_SECRET_KEY",
            "PGPASSWORD",
            "PGHOST",
            "PGUSER",
            "PGDATABASE",
            "PGPORT",
        }

        env: dict[str, str] = {}
        for key, value in os.environ.items():
            if key in blocked_exact:
                continue
            if any(key.startswith(prefix) for prefix in blocked_prefixes):
                continue
            env[key] = value

        # Explicitly clear DATABASE_URL to prevent load_dotenv() from
        # restoring a developer-specific PostgreSQL connection.
        env["DATABASE_URL"] = ""

        # Synthetic production values — never real secrets.
        env.update(
            {
                "DJANGO_SETTINGS_MODULE": "config.settings",
                "DJANGO_DEBUG": "False",
                "DJANGO_SECRET_KEY": (
                    "x7Kq9mP2vR8sT4uW6yZ0aB3cD5eF7gH9iJ1kL3nM5oP7qR9sT1uV3wX5yZ7aB9c"
                ),
                "DJANGO_ALLOWED_HOSTS": "curator.example.test",
                "CSRF_TRUSTED_ORIGINS": "https://curator.example.test",
                "DJANGO_TRUST_PROXY_SSL_HEADER": "True",
                "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
                "EMAIL_HOST": "smtp.example.test",
                "PRIVATE_COR_STORAGE_BACKEND": "filesystem",
                "PRIVATE_COR_STORAGE_ROOT": "/tmp/curator-deploy-check-private-cor",
                "DATABASE_ENGINE": "sqlite",
            }
        )
        return env

    def run_check(self, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
        env = self._base_env()
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [
                sys.executable,
                "manage.py",
                "check",
                "--deploy",
                "--fail-level",
                "ERROR",
            ],
            cwd=self._project_root(),
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
        )

    @staticmethod
    def message_ids(result: subprocess.CompletedProcess) -> set[str]:
        ids: set[str] = set()
        combined = (result.stdout or "") + (result.stderr or "")
        # Django check output format: "?: (warning.ID) message"
        pattern = re.compile(r"\(([\w.]+)\)")
        for match in pattern.finditer(combined):
            ids.add(match.group(1))
        return ids

    def test_production_settings_have_no_errors_and_only_accepted_warnings(self):
        """Gate: exit 0 under --fail-level ERROR; only accepted warnings remain."""
        result = self.run_check()
        self.assertEqual(
            result.returncode,
            0,
            msg=(
                "check --deploy --fail-level ERROR must exit 0.\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            ),
        )
        all_warnings = self.message_ids(result)
        unexpected = all_warnings - ACCEPTED_WARNINGS
        self.assertEqual(
            unexpected,
            set(),
            msg=(
                f"Unexpected warning IDs: {sorted(unexpected)}. "
                f"Accepted: {sorted(ACCEPTED_WARNINGS)}.\n"
                f"All captured warnings: {sorted(all_warnings)}.\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            ),
        )

    def test_positive_control_weak_secret_is_detected(self):
        """Prove the harness detects a deliberately weak SECRET_KEY (W009)."""
        result = self.run_check({"DJANGO_SECRET_KEY": "short"})
        ids = self.message_ids(result)
        self.assertIn(
            "security.W009",
            ids,
            msg=(
                "Positive control failed: weak SECRET_KEY must surface "
                f"security.W009. Observed IDs: {sorted(ids)}.\n"
                f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
            ),
        )
