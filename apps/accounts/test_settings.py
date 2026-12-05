import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONSOLE_BACKEND = "django.core.mail.backends.console.EmailBackend"
SMTP_BACKEND = "django.core.mail.backends.smtp.EmailBackend"


class EmailBackendSettingsTests(unittest.TestCase):
    def run_settings_import(
        self,
        *,
        debug,
        email_backend=None,
        email_host="smtp.example.test",
        private_cor_storage_root="",
    ):
        environment = os.environ.copy()
        environment["PYTHON_DOTENV_DISABLED"] = "1"
        for key in (
            "DATABASE_URL",
            "DATABASE_ENGINE",
            "POSTGRES_DB",
            "POSTGRES_USER",
            "POSTGRES_PASSWORD",
            "POSTGRES_HOST",
            "POSTGRES_PORT",
            "POSTGRES_TEST_DB",
            "POSTGRES_SSLMODE",
            "POSTGRES_SSLROOTCERT",
            "POSTGRES_CONNECT_TIMEOUT",
            "PRIVATE_COR_STORAGE_BACKEND",
            "PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS",
            "SUPABASE_COR_BUCKET",
            "SUPABASE_S3_ENDPOINT",
            "SUPABASE_S3_REGION",
            "SUPABASE_S3_ACCESS_KEY_ID",
            "SUPABASE_S3_SECRET_ACCESS_KEY",
            "SUPABASE_S3_CONNECT_TIMEOUT",
            "SUPABASE_S3_READ_TIMEOUT",
            "SUPABASE_S3_MAX_ATTEMPTS",
            "SUPABASE_S3_DOWNLOAD_ATTEMPTS",
            "EMAIL_PORT",
            "EMAIL_HOST_USER",
            "EMAIL_HOST_PASSWORD",
            "EMAIL_USE_TLS",
            "EMAIL_TIMEOUT",
            "DEFAULT_FROM_EMAIL",
        ):
            environment.pop(key, None)
        environment["DJANGO_DEBUG"] = debug
        environment["DJANGO_SECRET_KEY"] = "settings-test-key"
        environment["DJANGO_ALLOWED_HOSTS"] = "localhost"
        environment["DJANGO_SETTINGS_MODULE"] = "config.settings"
        environment["PRIVATE_COR_STORAGE_ROOT"] = private_cor_storage_root
        environment.pop("EMAIL_HOST", None)
        if email_host is not None:
            environment["EMAIL_HOST"] = email_host
        if email_backend is None:
            environment.pop("EMAIL_BACKEND", None)
        else:
            environment["EMAIL_BACKEND"] = email_backend

        return subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import config.settings; "
                    "print(config.settings.EMAIL_BACKEND); "
                    "print(config.settings.PRIVATE_COR_STORAGE_ROOT)"
                ),
            ],
            cwd=PROJECT_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_development_defaults_to_console_backend(self):
        result = self.run_settings_import(debug="True")

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(CONSOLE_BACKEND, result.stdout + result.stderr)
        self.assertIn(
            str(PROJECT_ROOT.parent / "private_cor_storage"),
            result.stdout + result.stderr,
        )

    def test_production_requires_private_storage_root(self):
        for root in ("", "   "):
            with self.subTest(root=repr(root)):
                result = self.run_settings_import(
                    debug="False",
                    email_backend=SMTP_BACKEND,
                    private_cor_storage_root=root,
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn("PRIVATE_COR_STORAGE_ROOT", result.stderr)
                self.assertIn("explicitly configured", result.stderr)

    def test_production_requires_nonblank_email_host(self):
        for email_host in (None, "", "   "):
            with self.subTest(email_host=email_host):
                result = self.run_settings_import(
                    debug="False",
                    email_backend=SMTP_BACKEND,
                    email_host=email_host,
                    private_cor_storage_root="configured",
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn("requires EMAIL_HOST", result.stderr)

    def test_production_non_smtp_backend_does_not_require_email_host(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            result = self.run_settings_import(
                debug="False",
                email_backend="django.core.mail.backends.locmem.EmailBackend",
                email_host=None,
                private_cor_storage_root=str(
                    Path(temporary_directory) / "private-cor"
                ),
            )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_production_rejects_default_and_explicit_console_backend(self):
        for backend in (None, CONSOLE_BACKEND):
            with self.subTest(backend=backend):
                with tempfile.TemporaryDirectory() as temporary_directory:
                    result = self.run_settings_import(
                        debug="False",
                        email_backend=backend,
                        private_cor_storage_root=str(
                            Path(temporary_directory) / "private-cor"
                        ),
                    )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn("non-console email backend", result.stderr)

    def test_production_accepts_configured_smtp_backend(self):
        with tempfile.TemporaryDirectory() as temporary_directory:
            storage_root = Path(temporary_directory) / "private-cor"
            environment = os.environ.copy()
            environment["PYTHON_DOTENV_DISABLED"] = "1"
            for key in (
                "DATABASE_URL",
                "DATABASE_ENGINE",
                "POSTGRES_DB",
                "POSTGRES_USER",
                "POSTGRES_PASSWORD",
                "POSTGRES_HOST",
                "POSTGRES_PORT",
                "POSTGRES_TEST_DB",
                "POSTGRES_SSLMODE",
                "POSTGRES_SSLROOTCERT",
                "POSTGRES_CONNECT_TIMEOUT",
                "PRIVATE_COR_STORAGE_BACKEND",
                "PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS",
                "SUPABASE_COR_BUCKET",
                "SUPABASE_S3_ENDPOINT",
                "SUPABASE_S3_REGION",
                "SUPABASE_S3_ACCESS_KEY_ID",
                "SUPABASE_S3_SECRET_ACCESS_KEY",
                "SUPABASE_S3_CONNECT_TIMEOUT",
                "SUPABASE_S3_READ_TIMEOUT",
                "SUPABASE_S3_MAX_ATTEMPTS",
                "SUPABASE_S3_DOWNLOAD_ATTEMPTS",
                "EMAIL_PORT",
                "EMAIL_USE_TLS",
                "EMAIL_TIMEOUT",
                "DEFAULT_FROM_EMAIL",
            ):
                environment.pop(key, None)
            environment.update(
                {
                    "DJANGO_DEBUG": "False",
                    "PYTHON_DOTENV_DISABLED": "1",
                    "DJANGO_SECRET_KEY": "settings-test-key",
                    "DJANGO_ALLOWED_HOSTS": "localhost",
                    "DJANGO_SETTINGS_MODULE": "config.settings",
                    "EMAIL_BACKEND": SMTP_BACKEND,
                    "EMAIL_HOST": "smtp.example.test",
                    "EMAIL_PORT": "587",
                    "EMAIL_HOST_USER": "test@example.test",
                    "EMAIL_HOST_PASSWORD": "test-password",
                    "PRIVATE_COR_STORAGE_ROOT": str(storage_root),
                }
            )
            result = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import config.settings; "
                        "from django.conf import settings; "
                        "from django.core.mail import get_connection; "
                        "connection = get_connection(); "
                        "assert connection.__class__.__module__ == "
                        "'django.core.mail.backends.smtp'; "
                        "assert settings.EMAIL_BACKEND == "
                        "'django.core.mail.backends.smtp.EmailBackend'; "
                        "assert settings.EMAIL_HOST == 'smtp.example.test'; "
                        "assert settings.EMAIL_HOST_USER == 'test@example.test'; "
                        "assert settings.EMAIL_HOST_PASSWORD == 'test-password'; "
                        "assert str(settings.PRIVATE_COR_STORAGE_ROOT) == "
                        f"{str(storage_root.resolve())!r}"
                    ),
                ],
                cwd=PROJECT_ROOT,
                env=environment,
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(result.returncode, 0, result.stderr)


class DatabaseSettingsTests(unittest.TestCase):
    def run_settings_import(self, **overrides):
        environment = os.environ.copy()
        environment["PYTHON_DOTENV_DISABLED"] = "1"
        for key in (
            "DATABASE_URL",
            "DATABASE_ENGINE",
            "POSTGRES_DB",
            "POSTGRES_USER",
            "POSTGRES_PASSWORD",
            "POSTGRES_HOST",
            "POSTGRES_PORT",
            "POSTGRES_TEST_DB",
            "POSTGRES_SSLMODE",
            "POSTGRES_SSLROOTCERT",
            "POSTGRES_CONNECT_TIMEOUT",
            "PGHOST",
            "PGHOSTADDR",
            "PGSERVICE",
            "PGSERVICEFILE",
            "EMAIL_HOST",
            "DJANGO_DEBUG",
            "DJANGO_SECRET_KEY",
            "DJANGO_ALLOWED_HOSTS",
            "DJANGO_TRUST_PROXY_SSL_HEADER",
            "CSRF_TRUSTED_ORIGINS",
            "EMAIL_BACKEND",
            "EMAIL_PORT",
            "EMAIL_HOST_USER",
            "EMAIL_HOST_PASSWORD",
            "EMAIL_USE_TLS",
            "EMAIL_TIMEOUT",
            "DEFAULT_FROM_EMAIL",
            "PRIVATE_COR_STORAGE_ROOT",
            "PRIVATE_COR_STORAGE_BACKEND",
            "PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS",
            "SUPABASE_COR_BUCKET",
            "SUPABASE_S3_ENDPOINT",
            "SUPABASE_S3_REGION",
            "SUPABASE_S3_ACCESS_KEY_ID",
            "SUPABASE_S3_SECRET_ACCESS_KEY",
            "SUPABASE_S3_CONNECT_TIMEOUT",
            "SUPABASE_S3_READ_TIMEOUT",
            "SUPABASE_S3_MAX_ATTEMPTS",
            "SUPABASE_S3_DOWNLOAD_ATTEMPTS",
        ):
            environment.pop(key, None)

        environment.update(
            {
                "DJANGO_DEBUG": "True",
                "DJANGO_SECRET_KEY": "settings-test-key",
                "DJANGO_ALLOWED_HOSTS": "localhost",
                "EMAIL_HOST": "smtp.example.test",
                "PRIVATE_COR_STORAGE_ROOT": str(PROJECT_ROOT / "test-private-cor"),
            }
        )
        environment.update(overrides)

        return subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import json; "
                    "import config.settings as settings; "
                    "print(json.dumps("
                    "{'engine': settings.DATABASE_ENGINE, "
                    "'database': settings.DATABASES['default'], "
                    "'debug': settings.DEBUG, "
                    "'staticfiles_backend': settings.STORAGES['staticfiles']['BACKEND'], "
                    "'middleware': settings.MIDDLEWARE, "
                    "'csrf_trusted_origins': settings.CSRF_TRUSTED_ORIGINS, "
                    "'secure_proxy_ssl_header': getattr(settings, "
                    "'SECURE_PROXY_SSL_HEADER', None)}, "
                    "default=str))"
                ),
            ],
            cwd=PROJECT_ROOT,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )

    def get_settings(self, result):
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_database_engine_defaults_to_sqlite(self):
        settings = self.get_settings(self.run_settings_import())

        self.assertEqual(settings["engine"], "sqlite")
        self.assertEqual(
            settings["database"]["ENGINE"],
            "django.db.backends.sqlite3",
        )
        self.assertEqual(
            settings["database"]["NAME"],
            str(PROJECT_ROOT / "db.sqlite3"),
        )

    def test_proxy_ssl_header_is_untrusted_by_default(self):
        settings = self.get_settings(self.run_settings_import())

        self.assertIsNone(settings["secure_proxy_ssl_header"])

    def test_proxy_ssl_header_can_be_explicitly_trusted(self):
        settings = self.get_settings(
            self.run_settings_import(DJANGO_TRUST_PROXY_SSL_HEADER="True")
        )

        self.assertEqual(
            settings["secure_proxy_ssl_header"],
            ["HTTP_X_FORWARDED_PROTO", "https"],
        )

    def test_production_does_not_trust_proxy_header_without_opt_in(self):
        settings = self.get_settings(
            self.run_settings_import(
                DJANGO_DEBUG="False",
                EMAIL_BACKEND=SMTP_BACKEND,
            )
        )

        self.assertIsNone(settings["secure_proxy_ssl_header"])

    def test_sqlite_development_keeps_django_static_storage(self):
        settings = self.get_settings(self.run_settings_import())

        self.assertTrue(settings["debug"])
        self.assertEqual(
            settings["staticfiles_backend"],
            "django.contrib.staticfiles.storage.StaticFilesStorage",
        )
        self.assertNotIn(
            "whitenoise.middleware.WhiteNoiseMiddleware",
            settings["middleware"],
        )

    def test_production_uses_whitenoise_and_manifest_static_storage(self):
        settings = self.get_settings(
            self.run_settings_import(
                DJANGO_DEBUG="False",
                EMAIL_BACKEND=SMTP_BACKEND,
                DJANGO_TRUST_PROXY_SSL_HEADER="True",
            )
        )

        self.assertEqual(
            settings["staticfiles_backend"],
            "whitenoise.storage.CompressedManifestStaticFilesStorage",
        )
        self.assertIn(
            "whitenoise.middleware.WhiteNoiseMiddleware",
            settings["middleware"],
        )
        self.assertEqual(
            settings["secure_proxy_ssl_header"],
            ["HTTP_X_FORWARDED_PROTO", "https"],
        )

    def test_csrf_trusted_origins_are_parsed_from_render_setting(self):
        settings = self.get_settings(
            self.run_settings_import(
                CSRF_TRUSTED_ORIGINS=(
                    "https://curator.example.test, https://staging.example.test"
                )
            )
        )

        self.assertEqual(
            settings["csrf_trusted_origins"],
            [
                "https://curator.example.test",
                "https://staging.example.test",
            ],
        )

    def test_explicit_sqlite_engine_uses_existing_database_path(self):
        settings = self.get_settings(
            self.run_settings_import(DATABASE_ENGINE="sqlite")
        )

        self.assertEqual(
            settings["database"]["NAME"],
            str(PROJECT_ROOT / "db.sqlite3"),
        )

    def test_explicit_postgresql_engine_is_supported(self):
        settings = self.get_settings(
            self.run_settings_import(DATABASE_ENGINE="postgresql")
        )

        self.assertEqual(settings["engine"], "postgresql")
        self.assertEqual(
            settings["database"]["ENGINE"],
            "django.db.backends.postgresql",
        )
        self.assertEqual(
            settings["database"]["OPTIONS"]["connect_timeout"],
            10,
        )

    def test_individual_postgresql_connection_timeout_can_be_configured(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_ENGINE="postgresql",
                POSTGRES_CONNECT_TIMEOUT="25",
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["connect_timeout"],
            25,
        )

    def test_postgresql_connection_timeout_accepts_inclusive_bounds(self):
        for timeout in ("1", "60"):
            with self.subTest(timeout=timeout):
                settings = self.get_settings(
                    self.run_settings_import(
                        DATABASE_ENGINE="postgresql",
                        POSTGRES_CONNECT_TIMEOUT=timeout,
                    )
                )

                self.assertEqual(
                    settings["database"]["OPTIONS"]["connect_timeout"],
                    int(timeout),
                )

    def test_postgres_connect_timeout_environment_overrides_database_url(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@db.example.test/curator"
                    "?connect_timeout=4"
                ),
                POSTGRES_CONNECT_TIMEOUT="25",
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["connect_timeout"],
            25,
        )

    def test_database_url_takes_precedence_and_decodes_credentials(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_ENGINE="sqlite",
                DATABASE_URL=(
                    "postgresql://curator:pass%40word@db.example.test:5432/"
                    "curator?sslmode=verify-full"
                ),
            )
        )

        self.assertEqual(settings["engine"], "postgresql")
        self.assertEqual(
            settings["database"]["ENGINE"],
            "django.db.backends.postgresql",
        )
        self.assertEqual(settings["database"]["NAME"], "curator")
        self.assertEqual(settings["database"]["USER"], "curator")
        self.assertEqual(settings["database"]["PASSWORD"], "pass@word")
        self.assertEqual(
            settings["database"]["OPTIONS"]["sslmode"],
            "verify-full",
        )
        self.assertFalse(
            settings["database"]["DISABLE_SERVER_SIDE_CURSORS"]
        )

    def test_query_database_name_does_not_replace_django_test_database(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@db.example.test/path_name"
                    "?dbname=query_name"
                ),
                POSTGRES_TEST_DB="curator_forum_test",
            )
        )

        self.assertEqual(settings["database"]["NAME"], "query_name")
        self.assertNotIn("dbname", settings["database"]["OPTIONS"])
        self.assertEqual(
            settings["database"]["TEST"]["NAME"],
            "curator_forum_test",
        )

    def test_query_database_name_is_used_for_test_database_collision_check(self):
        result = self.run_settings_import(
            DATABASE_URL=(
                "postgresql://curator:secret@db.example.test/path_name"
                "?dbname=curator_forum_test"
            )
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("must differ from the database", result.stderr)

    def test_database_url_defaults_remote_connections_to_full_tls(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL="postgresql://curator:secret@db.example.test/curator",
                DJANGO_DEBUG="False",
                EMAIL_BACKEND=SMTP_BACKEND,
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["sslmode"],
            "verify-full",
        )

    def test_database_url_preserves_loopback_without_tls_requirement(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL="postgresql://curator:secret@localhost/curator",
            )
        )

        self.assertNotIn(
            "sslmode",
            settings["database"].get("OPTIONS", {}),
        )

    def test_loopback_hostname_with_remote_hostaddr_requires_tls(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@localhost/curator"
                    "?hostaddr=198.51.100.10"
                ),
                DJANGO_DEBUG="False",
                EMAIL_BACKEND=SMTP_BACKEND,
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["sslmode"],
            "verify-full",
        )

    def test_loopback_hostname_with_remote_host_option_requires_tls(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@localhost/curator"
                    "?host=db.example.test"
                ),
                DJANGO_DEBUG="False",
                EMAIL_BACKEND=SMTP_BACKEND,
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["sslmode"],
            "verify-full",
        )

    def test_loopback_hostname_with_loopback_hostaddr_keeps_local_tls_default(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@localhost/curator"
                    "?hostaddr=127.0.0.1"
                ),
                DJANGO_DEBUG="False",
                EMAIL_BACKEND=SMTP_BACKEND,
            )
        )

        self.assertNotIn(
            "sslmode",
            settings["database"].get("OPTIONS", {}),
        )

    def test_remote_hostaddr_cannot_override_explicit_weak_tls(self):
        result = self.run_settings_import(
            DATABASE_URL=(
                "postgresql://curator:secret@localhost/curator"
                "?hostaddr=198.51.100.10&sslmode=verify-full"
            ),
            POSTGRES_SSLMODE="require",
            DJANGO_DEBUG="False",
            EMAIL_BACKEND=SMTP_BACKEND,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("sslmode=verify-full", result.stderr)

    def test_remote_url_uses_finite_default_connection_timeout(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@db.example.test/curator"
                )
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["connect_timeout"],
            10,
        )

    def test_database_url_preserves_explicit_connection_timeout(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@db.example.test/curator"
                    "?connect_timeout=4"
                )
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["connect_timeout"],
            4,
        )

    def test_database_url_rejects_non_postgresql_schemes(self):
        result = self.run_settings_import(
            DATABASE_URL="mysql://user:password@db.example.test/curator"
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)
        self.assertIn("DATABASE_URL must use", result.stderr)

    def test_database_url_rejects_weak_tls_for_remote_production(self):
        result = self.run_settings_import(
            DATABASE_URL=(
                "postgresql://curator:secret@db.example.test/curator"
                "?sslmode=require"
            ),
            DJANGO_DEBUG="False",
            EMAIL_BACKEND=SMTP_BACKEND,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)
        self.assertIn("sslmode=verify-full", result.stderr)

    def test_postgres_sslmode_environment_overrides_database_url(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@db.example.test/curator"
                    "?sslmode=require"
                ),
                POSTGRES_SSLMODE="verify-full",
                DJANGO_DEBUG="False",
                EMAIL_BACKEND=SMTP_BACKEND,
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["sslmode"],
            "verify-full",
        )

    def test_postgres_sslrootcert_environment_overrides_database_url(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@db.example.test/curator"
                    "?sslmode=verify-full&sslrootcert=%2Furl%2Fca.pem"
                ),
                POSTGRES_SSLROOTCERT="/environment/ca.pem",
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["sslrootcert"],
            "/environment/ca.pem",
        )

    def test_invalid_database_engine_is_rejected(self):
        result = self.run_settings_import(DATABASE_ENGINE="mysql")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)
        self.assertIn("DATABASE_ENGINE must be either", result.stderr)

    def test_postgresql_test_database_must_differ_from_application_database(self):
        result = self.run_settings_import(
            DATABASE_ENGINE="postgresql",
            POSTGRES_DB="curator",
            POSTGRES_TEST_DB="curator",
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ImproperlyConfigured", result.stderr)
        self.assertIn("must differ from POSTGRES_DB", result.stderr)

    def test_distinct_postgresql_test_database_is_accepted(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_ENGINE="postgresql",
                POSTGRES_DB="curator",
                POSTGRES_TEST_DB="curator_test",
            )
        )

        self.assertEqual(settings["database"]["NAME"], "curator")
        self.assertEqual(settings["database"]["TEST"]["NAME"], "curator_test")

    def test_postgresql_test_database_keeps_existing_default_name(self):
        settings = self.get_settings(
            self.run_settings_import(DATABASE_ENGINE="postgresql")
        )

        self.assertEqual(
            settings["database"]["TEST"]["NAME"],
            "curator_forum_test",
        )

    def test_remote_postgresql_defaults_to_full_tls_verification(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_ENGINE="postgresql",
                POSTGRES_HOST="db.example.test",
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["sslmode"],
            "verify-full",
        )

    def test_postgresql_ca_certificate_is_passed_to_driver_options(self):
        certificate_path = str(PROJECT_ROOT / "test-ca.crt")
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_ENGINE="postgresql",
                POSTGRES_HOST="db.example.test",
                POSTGRES_SSLROOTCERT=certificate_path,
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["sslrootcert"],
            certificate_path,
        )

    def test_loopback_postgresql_hosts_do_not_require_certificate_verification(self):
        for host in ("localhost", "127.0.0.1", "::1"):
            with self.subTest(host=host):
                settings = self.get_settings(
                    self.run_settings_import(
                        DATABASE_ENGINE="postgresql",
                        POSTGRES_HOST=host,
                    )
                )

                self.assertNotIn(
                    "sslmode",
                    settings["database"].get("OPTIONS", {}),
                )

    def test_production_remote_postgresql_rejects_non_full_tls_modes(self):
        for sslmode in ("require", "verify-ca"):
            with self.subTest(sslmode=sslmode):
                result = self.run_settings_import(
                    DATABASE_ENGINE="postgresql",
                    POSTGRES_HOST="db.example.test",
                    POSTGRES_SSLMODE=sslmode,
                    DJANGO_DEBUG="False",
                    EMAIL_BACKEND=SMTP_BACKEND,
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn(
                    "require POSTGRES_SSLMODE=verify-full",
                    result.stderr,
                )

    def test_production_remote_postgresql_accepts_full_tls_verification(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_ENGINE="postgresql",
                POSTGRES_HOST="db.example.test",
                POSTGRES_SSLMODE="verify-full",
                DJANGO_DEBUG="False",
                EMAIL_BACKEND=SMTP_BACKEND,
            )
        )

        self.assertEqual(
            settings["database"]["OPTIONS"]["sslmode"],
            "verify-full",
        )

    def test_loopback_hostname_with_loopback_hostaddr_keeps_local_tls_exemption(self):
        settings = self.get_settings(
            self.run_settings_import(
                DATABASE_URL=(
                    "postgresql://curator:secret@localhost/curator"
                    "?hostaddr=127.0.0.1"
                )
            )
        )

        self.assertNotEqual(
            settings["database"]["OPTIONS"].get("sslmode"),
            "verify-full",
        )

    def test_invalid_database_url_connection_timeouts_are_rejected(self):
        for timeout in ("0", "-1", "abc", "61", "600"):
            with self.subTest(timeout=timeout):
                result = self.run_settings_import(
                    DATABASE_URL=(
                        "postgresql://curator:secret@db.example.test/curator"
                        f"?connect_timeout={timeout}"
                    )
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn("connect_timeout", result.stderr)

    def test_postgresql_settings_reject_invalid_connection_timeouts(self):
        for timeout in ("not-a-number", "0", "61"):
            with self.subTest(timeout=timeout):
                result = self.run_settings_import(
                    DATABASE_ENGINE="postgresql",
                    POSTGRES_CONNECT_TIMEOUT=timeout,
                )

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertIn("POSTGRES_CONNECT_TIMEOUT", result.stderr)
