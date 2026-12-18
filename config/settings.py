"""Settings for the Curator class forum."""

import math
import os
from copy import deepcopy
from ipaddress import ip_address
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured
from django.utils.log import DEFAULT_LOGGING
from dotenv import load_dotenv

from config.storage_settings import build_cor_storage_config


BASE_DIR = Path(__file__).resolve().parent.parent
_POSTGRES_ROUTING_OPTIONS = frozenset({"service", "servicefile", "conninfo"})
load_dotenv(BASE_DIR / ".env")


def _is_loopback_postgres_address(address):
    try:
        return ip_address(address).is_loopback
    except ValueError:
        return False


def _is_loopback_postgres_host(host):
    if not isinstance(host, str):
        return False
    hosts = host.split(",")
    return bool(hosts) and all(
        candidate.strip().lower() in {"localhost", "127.0.0.1", "::1"}
        for candidate in hosts
    )


def _is_local_postgres_target(host, options):
    if not _is_loopback_postgres_host(host):
        return False

    normalized_options = {
        str(key).lower(): value for key, value in options.items()
    }
    options_host = normalized_options.get("host")
    if options_host is not None and not _is_loopback_postgres_host(
        options_host
    ):
        return False

    hostaddr = normalized_options.get("hostaddr")
    if hostaddr is not None:
        hostaddrs = (
            hostaddr.split(",")
            if isinstance(hostaddr, str)
            else hostaddr
            if isinstance(hostaddr, (list, tuple))
            else ()
        )
        if not hostaddrs or not all(
            _is_loopback_postgres_address(str(address).strip())
            for address in hostaddrs
        ):
            return False

    if any(key in normalized_options for key in _POSTGRES_ROUTING_OPTIONS):
        return False

    if any(os.getenv(name) for name in ("PGSERVICE", "PGSERVICEFILE")):
        return False

    for name in ("PGHOST", "PGHOSTADDR"):
        environment_target = os.getenv(name)
        if environment_target:
            is_local = (
                _is_loopback_postgres_host(environment_target)
                if name == "PGHOST"
                else all(
                    _is_loopback_postgres_address(address.strip())
                    for address in environment_target.split(",")
                )
            )
            if not is_local:
                return False

    return True


POSTGRES_CONNECT_TIMEOUT_DEFAULT = 10
POSTGRES_CONNECT_TIMEOUT_MAX = 60


def _parse_postgres_connect_timeout(value, setting_name):
    try:
        timeout = int(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise ImproperlyConfigured(
            f"{setting_name} must be an integer from 1 to "
            f"{POSTGRES_CONNECT_TIMEOUT_MAX} seconds."
        ) from error

    if not 1 <= timeout <= POSTGRES_CONNECT_TIMEOUT_MAX:
        raise ImproperlyConfigured(
            f"{setting_name} must be an integer from 1 to "
            f"{POSTGRES_CONNECT_TIMEOUT_MAX} seconds."
        )
    return timeout


DEBUG = os.getenv("DJANGO_DEBUG", "True").lower() in {"true", "1", "yes"}

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise ValueError("DJANGO_SECRET_KEY must be set when DJANGO_DEBUG is false.")
    SECRET_KEY = "django-insecure-local-development-only"

ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1").split(",")
    if host.strip()
]
CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]
TRUST_PROXY_SSL_HEADER = (
    os.getenv("DJANGO_TRUST_PROXY_SSL_HEADER", "False").lower()
    in {"true", "1", "yes"}
)
if TRUST_PROXY_SSL_HEADER:
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")

INSTITUTIONAL_EMAIL_DOMAIN = os.getenv(
    "INSTITUTIONAL_EMAIL_DOMAIN",
    "iskolarngbayan.pup.edu.ph",
).strip().lower()

EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend",
).strip()
SMTP_EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
if not DEBUG and EMAIL_BACKEND == "django.core.mail.backends.console.EmailBackend":
    raise ImproperlyConfigured(
        "Production requires EMAIL_BACKEND to be a non-console email backend "
        "when DJANGO_DEBUG=False."
    )
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
if (
    not DEBUG
    and EMAIL_BACKEND == SMTP_EMAIL_BACKEND
    and not EMAIL_HOST.strip()
):
    raise ImproperlyConfigured(
        "Production SMTP requires EMAIL_HOST when DJANGO_DEBUG=False."
    )
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() in {"true", "1", "yes"}
EMAIL_TIMEOUT = float(os.getenv("EMAIL_TIMEOUT", "10"))
if not math.isfinite(EMAIL_TIMEOUT) or EMAIL_TIMEOUT <= 0:
    raise ValueError("EMAIL_TIMEOUT must be a finite positive number of seconds.")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "Curator <noreply@localhost>")
EMAIL_VERIFICATION_TOKEN_TTL = 24 * 60 * 60

cor_storage_config = build_cor_storage_config(os.environ, DEBUG, base_dir=BASE_DIR)
PRIVATE_COR_STORAGE_ROOT = cor_storage_config.filesystem_root
PRIVATE_COR_STORAGE_BACKEND = cor_storage_config.backend
PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS = (
    cor_storage_config.allow_legacy_bare_fs_refs
)
PRIVATE_COR_UPLOADS_ENABLED = cor_storage_config.uploads_enabled
SUPABASE_COR_BUCKET = cor_storage_config.supabase_bucket
SUPABASE_S3_ENDPOINT = cor_storage_config.supabase_endpoint
SUPABASE_S3_REGION = cor_storage_config.supabase_region
SUPABASE_S3_ACCESS_KEY_ID = cor_storage_config.supabase_access_key_id
SUPABASE_S3_SECRET_ACCESS_KEY = cor_storage_config.supabase_secret_access_key
SUPABASE_S3_CONNECT_TIMEOUT = cor_storage_config.s3_connect_timeout
SUPABASE_S3_READ_TIMEOUT = cor_storage_config.s3_read_timeout
SUPABASE_S3_MAX_ATTEMPTS = cor_storage_config.s3_total_max_attempts
SUPABASE_S3_DOWNLOAD_ATTEMPTS = cor_storage_config.s3_download_attempts

# Application definition

INSTALLED_APPS = [
    # Django built-in applications
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    # Shared application
    "core",
    # Curator feature applications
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
if not DEBUG:
    MIDDLEWARE.insert(1, "whitenoise.middleware.WhiteNoiseMiddleware")

LOGGING = deepcopy(DEFAULT_LOGGING)
LOGGING["filters"]["redact_verification_tokens"] = {
    "()": "apps.accounts.logging.RedactVerificationTokenFilter",
}
for handler_name in ("console", "mail_admins"):
    LOGGING["handlers"][handler_name].setdefault("filters", []).append(
        "redact_verification_tokens"
    )
# Prevent third-party S3 SDK loggers from emitting signed URLs or headers.
for s3_logger_name in ("botocore", "boto3", "s3transfer"):
    LOGGING["loggers"][s3_logger_name] = {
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


# Database
# https://docs.djangoproject.com/en/5.2/ref/settings/#databases

DATABASE_URL = os.getenv("DATABASE_URL", "").strip()
DATABASE_ENGINE = os.getenv("DATABASE_ENGINE", "sqlite").strip().lower()

if DATABASE_URL:
    database_url_scheme = DATABASE_URL.partition("://")[0].lower()
    if database_url_scheme not in {"postgres", "postgresql"}:
        raise ImproperlyConfigured(
            "DATABASE_URL must use the postgres:// or postgresql:// scheme."
        )

    url_database = dj_database_url.parse(
        DATABASE_URL,
        conn_max_age=60,
        conn_health_checks=True,
    )
    DATABASE_ENGINE = "postgresql"
    postgres_host = url_database["HOST"].strip()
    postgres_options = url_database.setdefault("OPTIONS", {})
    query_database_name = postgres_options.pop("dbname", None)
    if query_database_name:
        url_database["NAME"] = query_database_name
    if not postgres_host or not url_database["NAME"]:
        raise ImproperlyConfigured(
            "DATABASE_URL must include a PostgreSQL host and database name."
        )

    is_local_postgres_host = _is_local_postgres_target(
        postgres_host,
        postgres_options,
    )
    postgres_test_database_name = os.getenv(
        "POSTGRES_TEST_DB",
        "curator_forum_test",
    )
    if url_database["NAME"] == postgres_test_database_name:
        raise ImproperlyConfigured(
            "POSTGRES_TEST_DB must differ from the database configured by "
            "DATABASE_URL."
        )

    environment_connect_timeout = os.getenv(
        "POSTGRES_CONNECT_TIMEOUT",
        "",
    ).strip()
    if environment_connect_timeout:
        postgres_options["connect_timeout"] = _parse_postgres_connect_timeout(
            environment_connect_timeout,
            "POSTGRES_CONNECT_TIMEOUT",
        )
    else:
        postgres_options["connect_timeout"] = _parse_postgres_connect_timeout(
            postgres_options.get(
                "connect_timeout",
                POSTGRES_CONNECT_TIMEOUT_DEFAULT,
            ),
            "DATABASE_URL connect_timeout",
        )

    postgres_sslmode = (
        os.getenv("POSTGRES_SSLMODE", "").strip().lower()
        or str(postgres_options.get("sslmode", "")).strip().lower()
    )
    if not postgres_sslmode and not is_local_postgres_host:
        postgres_sslmode = "verify-full"
    if (
        not DEBUG
        and not is_local_postgres_host
        and postgres_sslmode != "verify-full"
    ):
        raise ImproperlyConfigured(
            "Remote PostgreSQL connections require sslmode=verify-full "
            "in DATABASE_URL when DJANGO_DEBUG=False."
        )
    if postgres_sslmode:
        postgres_options["sslmode"] = postgres_sslmode
    postgres_sslrootcert = os.getenv("POSTGRES_SSLROOTCERT", "").strip()
    if postgres_sslrootcert:
        postgres_options["sslrootcert"] = postgres_sslrootcert

    url_database["TEST"] = {"NAME": postgres_test_database_name}
    DATABASES = {"default": url_database}

elif DATABASE_ENGINE == "postgresql":
    postgres_database_name = os.getenv("POSTGRES_DB", "curator_forum")
    postgres_test_database_name = os.getenv(
        "POSTGRES_TEST_DB",
        "curator_forum_test",
    )
    if postgres_database_name == postgres_test_database_name:
        raise ImproperlyConfigured(
            "POSTGRES_TEST_DB must differ from POSTGRES_DB to protect the "
            "application database during tests."
        )

    postgres_host = os.getenv("POSTGRES_HOST", "127.0.0.1").strip()
    is_local_postgres_host = _is_local_postgres_target(
        postgres_host,
        {},
    )
    postgres_sslmode = os.getenv("POSTGRES_SSLMODE", "").strip().lower()
    if not postgres_sslmode and not is_local_postgres_host:
        postgres_sslmode = "verify-full"

    if (
        not DEBUG
        and not is_local_postgres_host
        and postgres_sslmode != "verify-full"
    ):
        raise ImproperlyConfigured(
            "Remote PostgreSQL connections require POSTGRES_SSLMODE=verify-full "
            "when DJANGO_DEBUG=False."
        )

    raw_connect_timeout = os.getenv(
        "POSTGRES_CONNECT_TIMEOUT",
        str(POSTGRES_CONNECT_TIMEOUT_DEFAULT),
    ).strip()
    if not raw_connect_timeout:
        raw_connect_timeout = str(POSTGRES_CONNECT_TIMEOUT_DEFAULT)
    postgres_options = {
        "connect_timeout": _parse_postgres_connect_timeout(
            raw_connect_timeout,
            "POSTGRES_CONNECT_TIMEOUT",
        )
    }
    if postgres_sslmode:
        postgres_options["sslmode"] = postgres_sslmode
    postgres_sslrootcert = os.getenv("POSTGRES_SSLROOTCERT", "").strip()
    if postgres_sslrootcert:
        postgres_options["sslrootcert"] = postgres_sslrootcert

    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": postgres_database_name,
            "USER": os.getenv("POSTGRES_USER", "curator_dev"),
            "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
            "HOST": postgres_host,
            "PORT": os.getenv("POSTGRES_PORT", "5432"),
            "TEST": {
                "NAME": postgres_test_database_name,
            },
            **({"OPTIONS": postgres_options} if postgres_options else {}),
        }
    }

elif DATABASE_ENGINE == "sqlite":
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

else:
    raise ImproperlyConfigured(
        "DATABASE_ENGINE must be either 'postgresql' or 'sqlite'."
    )

# Refuse remote test database create/drop when using the default settings
# module. Automated tests must use config.settings_test (local PostgreSQL).
TEST_RUNNER = "config.runners.LoopbackOnlyDiscoverRunner"


# Password validation
# https://docs.djangoproject.com/en/5.2/ref/settings/#auth-password-validators

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "apps.accounts.validators.UppercaseCharacterValidator",
    },
    {
        "NAME": "apps.accounts.validators.LowercaseCharacterValidator",
    },
    {
        "NAME": "apps.accounts.validators.DigitCharacterValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
]


# Internationalization
# https://docs.djangoproject.com/en/5.2/topics/i18n/

LANGUAGE_CODE = "en-us"

TIME_ZONE = "Asia/Manila"

USE_I18N = True

USE_TZ = True


# Static files (CSS, JavaScript, Images)
# https://docs.djangoproject.com/en/5.2/howto/static-files/

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STORAGES = {
    "default": {
        "BACKEND": "django.core.files.storage.FileSystemStorage",
    },
    "staticfiles": {
        "BACKEND": (
            "django.contrib.staticfiles.storage.StaticFilesStorage"
            if DEBUG
            else "whitenoise.storage.CompressedManifestStaticFilesStorage"
        ),
    },
}

# Default primary key field type
# https://docs.djangoproject.com/en/5.2/ref/settings/#default-auto-field

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

AUTH_USER_MODEL = "accounts.User"

LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "accounts:dashboard"
LOGOUT_REDIRECT_URL = "accounts:login"

SESSION_COOKIE_AGE = 14 * 24 * 60 * 60
SESSION_EXPIRE_AT_BROWSER_CLOSE = False
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SAMESITE = "Lax"
SECURE_SSL_REDIRECT = not DEBUG
SECURE_HSTS_SECONDS = 31_536_000 if not DEBUG else 0
SECURE_HSTS_INCLUDE_SUBDOMAINS = not DEBUG
