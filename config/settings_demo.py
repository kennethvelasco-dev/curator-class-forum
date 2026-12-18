"""Isolated settings for the local Curator demonstration environment.

This module intentionally does not import the production or test settings and
reads configuration only from the repository-root .env.demo file.
"""

import os
from copy import deepcopy
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.log import DEFAULT_LOGGING
from dotenv import dotenv_values

from config.storage_settings import build_cor_storage_config


BASE_DIR = Path(__file__).resolve().parent.parent
DEMO_ENV_FILE = (
    Path.home()
    / "AppData"
    / "Local"
    / "CuratorClassForum"
    / "Demo"
    / ".env.demo"
)
if not DEMO_ENV_FILE.is_file():
    raise ImproperlyConfigured(
        "Local demo settings require the demo .env.demo file."
    )

# Do not populate os.environ: production variables present in the parent
# process must never become configuration fallbacks for this settings module.
_DEMO_ENV = {
    key: value.strip() if isinstance(value, str) else value
    for key, value in dotenv_values(DEMO_ENV_FILE).items()
}

_FORBIDDEN_PROCESS_DB_ENV = (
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
    "PGSERVICE",
    "PGSERVICEFILE",
    "PGHOST",
    "PGHOSTADDR",
    "PGPORT",
    "PGDATABASE",
    "PGUSER",
    "PGPASSWORD",
    "PGOPTIONS",
)
_inherited_db_settings = [
    name for name in _FORBIDDEN_PROCESS_DB_ENV if os.environ.get(name)
]
if _inherited_db_settings:
    raise ImproperlyConfigured(
        "Remove inherited database-routing variables before starting the "
        "demo: " + ", ".join(_inherited_db_settings)
    )

_REQUIRED_DEMO_VALUES = (
    "DJANGO_SECRET_KEY",
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "PRIVATE_COR_STORAGE_ROOT",
)
_missing_demo_values = [
    key for key in _REQUIRED_DEMO_VALUES if not _DEMO_ENV.get(key)
]
if _missing_demo_values:
    raise ImproperlyConfigured(
        "Local demo configuration is incomplete; set the required values in "
        ".env.demo: " + ", ".join(_missing_demo_values)
    )

if _DEMO_ENV.get("DATABASE_URL", "").strip():
    raise ImproperlyConfigured(
        "DATABASE_URL is not accepted by local demo settings."
    )

if _DEMO_ENV["POSTGRES_DB"] != "curator_forum_demo":
    raise ImproperlyConfigured(
        "POSTGRES_DB must be curator_forum_demo in local demo settings."
    )
if _DEMO_ENV["POSTGRES_USER"] != "curator_demo":
    raise ImproperlyConfigured(
        "POSTGRES_USER must be curator_demo in local demo settings."
    )
if _DEMO_ENV["POSTGRES_HOST"] != "127.0.0.1":
    raise ImproperlyConfigured(
        "POSTGRES_HOST must be 127.0.0.1 in local demo settings."
    )
if _DEMO_ENV["POSTGRES_PORT"] != "5433":
    raise ImproperlyConfigured(
        "POSTGRES_PORT must be 5433 in local demo settings."
    )
if len(_DEMO_ENV["POSTGRES_PASSWORD"]) < 32:
    raise ImproperlyConfigured(
        "POSTGRES_PASSWORD in .env.demo must contain at least 32 characters."
    )

DEBUG = True
SECRET_KEY = _DEMO_ENV["DJANGO_SECRET_KEY"]
ALLOWED_HOSTS = ["localhost", "127.0.0.1", "[::1]"]
CSRF_TRUSTED_ORIGINS = []

# Demo settings are local-only. Refuse non-loopback allowed hosts to prevent
# accidental use outside a local demonstration environment.
_non_loopback_hosts = [
    host for host in ALLOWED_HOSTS
    if host not in {"localhost", "127.0.0.1", "[::1]"}
]
if _non_loopback_hosts:
    raise ImproperlyConfigured(
        "Demo settings must only allow loopback hosts: "
        + ", ".join(_non_loopback_hosts)
    )
INSTITUTIONAL_EMAIL_DOMAIN = _DEMO_ENV.get(
    "INSTITUTIONAL_EMAIL_DOMAIN", "iskolarngbayan.pup.edu.ph"
).lower()

# Demo email is routed only to the loopback Mailpit SMTP listener. The
# application runs on the host, while Compose publishes Mailpit's SMTP port
# on the loopback interface.
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = _DEMO_ENV.get("EMAIL_HOST", "127.0.0.1").strip()
EMAIL_PORT = int(_DEMO_ENV.get("EMAIL_PORT", "1025"))
if EMAIL_HOST not in {"127.0.0.1", "localhost", "[::1]", "::1"}:
    raise ImproperlyConfigured(
        "Demo settings only permit loopback Mailpit SMTP hosts."
    )
if EMAIL_PORT != 1025:
    raise ImproperlyConfigured("Demo Mailpit SMTP port must be 1025.")
EMAIL_HOST_USER = ""
EMAIL_HOST_PASSWORD = ""
EMAIL_USE_TLS = False
EMAIL_TIMEOUT = 10
DEFAULT_FROM_EMAIL = "Curator Demo <noreply@localhost>"
EMAIL_VERIFICATION_TOKEN_TTL = 24 * 60 * 60

# CoR storage uses the shared validation mechanism; local filesystem only.
# No Supabase dependencies are introduced in the demo.
_cor_storage_config = build_cor_storage_config(
    _DEMO_ENV,
    DEBUG,
    base_dir=BASE_DIR,
)
PRIVATE_COR_STORAGE_BACKEND = _cor_storage_config.backend
PRIVATE_COR_STORAGE_ROOT = _cor_storage_config.filesystem_root
PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS = _cor_storage_config.allow_legacy_bare_fs_refs
PRIVATE_COR_UPLOADS_ENABLED = _cor_storage_config.uploads_enabled
SUPABASE_COR_BUCKET = _cor_storage_config.supabase_bucket
SUPABASE_S3_ENDPOINT = _cor_storage_config.supabase_endpoint
SUPABASE_S3_REGION = _cor_storage_config.supabase_region
SUPABASE_S3_ACCESS_KEY_ID = _cor_storage_config.supabase_access_key_id
SUPABASE_S3_SECRET_ACCESS_KEY = _cor_storage_config.supabase_secret_access_key
SUPABASE_S3_CONNECT_TIMEOUT = _cor_storage_config.s3_connect_timeout
SUPABASE_S3_READ_TIMEOUT = _cor_storage_config.s3_read_timeout
SUPABASE_S3_MAX_ATTEMPTS = _cor_storage_config.s3_total_max_attempts
SUPABASE_S3_DOWNLOAD_ATTEMPTS = _cor_storage_config.s3_download_attempts

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",
    "apps.accounts.apps.AccountsConfig",
    "apps.servers.apps.ServersConfig",
    "apps.channels.apps.ChannelsConfig",
    "apps.discussions.apps.DiscussionsConfig",
    "apps.announcements.apps.AnnouncementsConfig",
    "apps.notifications.apps.NotificationsConfig",
    "apps.moderation.apps.ModerationConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

LOGGING = deepcopy(DEFAULT_LOGGING)
LOGGING["filters"]["redact_verification_tokens"] = {
    "()": "apps.accounts.logging.RedactVerificationTokenFilter",
}
for _handler_name in ("console", "mail_admins"):
    LOGGING["handlers"][_handler_name].setdefault("filters", []).append(
        "redact_verification_tokens"
    )
for _s3_logger_name in ("botocore", "boto3", "s3transfer"):
    LOGGING["loggers"][_s3_logger_name] = {
        "handlers": ["console"],
        "level": "WARNING",
        "propagate": False,
    }

ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "apps.notifications.context_processors.notification_center",
                "apps.servers.workspace_context.server_workspace",
            ],
        },
    },
]
WSGI_APPLICATION = "config.wsgi.application"

DATABASE_ENGINE = "postgresql"
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": _DEMO_ENV["POSTGRES_DB"],
        "USER": _DEMO_ENV["POSTGRES_USER"],
        "PASSWORD": _DEMO_ENV["POSTGRES_PASSWORD"],
        "HOST": _DEMO_ENV["POSTGRES_HOST"],
        "PORT": _DEMO_ENV["POSTGRES_PORT"],
        "CONN_MAX_AGE": 0,
        "CONN_HEALTH_CHECKS": False,
        "OPTIONS": {"connect_timeout": 5, "sslmode": "disable"},
        "TEST": {"NAME": "curator_forum_demo_test"},
    }
}
TEST_RUNNER = "config.runners.LoopbackOnlyDiscoverRunner"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "apps.accounts.validators.UppercaseCharacterValidator"},
    {"NAME": "apps.accounts.validators.LowercaseCharacterValidator"},
    {"NAME": "apps.accounts.validators.DigitCharacterValidator"},
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Manila"
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {
        "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"
    },
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "accounts:dashboard"
LOGOUT_REDIRECT_URL = "accounts:login"
SESSION_COOKIE_AGE = 14 * 24 * 60 * 60
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_SSL_REDIRECT = False
SECURE_HSTS_SECONDS = 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = False
