"""Settings for the Curator class forum."""

import math
import os
from copy import deepcopy
from pathlib import Path

from django.core.exceptions import ImproperlyConfigured
from django.utils.log import DEFAULT_LOGGING
from dotenv import load_dotenv


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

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

INSTITUTIONAL_EMAIL_DOMAIN = os.getenv(
    "INSTITUTIONAL_EMAIL_DOMAIN",
    "iskolarngbayan.pup.edu.ph",
).strip().lower()

EMAIL_BACKEND = os.getenv(
    "EMAIL_BACKEND",
    "django.core.mail.backends.console.EmailBackend",
).strip()
if not DEBUG and EMAIL_BACKEND == "django.core.mail.backends.console.EmailBackend":
    raise ImproperlyConfigured(
        "Production requires EMAIL_BACKEND to be a non-console email backend "
        "when DJANGO_DEBUG=False."
    )
EMAIL_HOST = os.getenv("EMAIL_HOST", "")
EMAIL_PORT = int(os.getenv("EMAIL_PORT", "587"))
EMAIL_HOST_USER = os.getenv("EMAIL_HOST_USER", "")
EMAIL_HOST_PASSWORD = os.getenv("EMAIL_HOST_PASSWORD", "")
EMAIL_USE_TLS = os.getenv("EMAIL_USE_TLS", "True").lower() in {"true", "1", "yes"}
EMAIL_TIMEOUT = float(os.getenv("EMAIL_TIMEOUT", "10"))
if not math.isfinite(EMAIL_TIMEOUT) or EMAIL_TIMEOUT <= 0:
    raise ValueError("EMAIL_TIMEOUT must be a finite positive number of seconds.")
DEFAULT_FROM_EMAIL = os.getenv("DEFAULT_FROM_EMAIL", "Curator <noreply@localhost>")
EMAIL_VERIFICATION_TOKEN_TTL = 24 * 60 * 60

private_cor_storage_value = os.getenv("PRIVATE_COR_STORAGE_ROOT")
if not private_cor_storage_value or not private_cor_storage_value.strip():
    if not DEBUG:
        raise ImproperlyConfigured(
            "PRIVATE_COR_STORAGE_ROOT must be explicitly configured when "
            "DJANGO_DEBUG=False."
        )
    private_cor_storage_root = BASE_DIR.parent / "private_cor_storage"
else:
    private_cor_storage_root = Path(private_cor_storage_value.strip()).expanduser()

if not private_cor_storage_root.is_absolute():
    private_cor_storage_root = BASE_DIR / private_cor_storage_root
PRIVATE_COR_STORAGE_ROOT = private_cor_storage_root.resolve()
# Private CoR storage backend
PRIVATE_COR_STORAGE_BACKEND = os.getenv(
    "PRIVATE_COR_STORAGE_BACKEND",
    "filesystem",
).strip().lower()

if PRIVATE_COR_STORAGE_BACKEND not in {"filesystem", "supabase_s3"}:
    raise ImproperlyConfigured(
        "PRIVATE_COR_STORAGE_BACKEND must be either "
        "'filesystem' or 'supabase_s3'."
    )

SUPABASE_COR_BUCKET = os.getenv("SUPABASE_COR_BUCKET", "").strip()
SUPABASE_S3_ENDPOINT = os.getenv("SUPABASE_S3_ENDPOINT", "").strip()
SUPABASE_S3_REGION = os.getenv("SUPABASE_S3_REGION", "").strip()
SUPABASE_S3_ACCESS_KEY_ID = os.getenv(
    "SUPABASE_S3_ACCESS_KEY_ID",
    "",
).strip()
SUPABASE_S3_SECRET_ACCESS_KEY = os.getenv(
    "SUPABASE_S3_SECRET_ACCESS_KEY",
    "",
).strip()

if PRIVATE_COR_STORAGE_BACKEND == "supabase_s3":
    required_supabase_storage_settings = {
        "SUPABASE_COR_BUCKET": SUPABASE_COR_BUCKET,
        "SUPABASE_S3_ENDPOINT": SUPABASE_S3_ENDPOINT,
        "SUPABASE_S3_REGION": SUPABASE_S3_REGION,
        "SUPABASE_S3_ACCESS_KEY_ID": SUPABASE_S3_ACCESS_KEY_ID,
        "SUPABASE_S3_SECRET_ACCESS_KEY": SUPABASE_S3_SECRET_ACCESS_KEY,
    }

    missing_supabase_storage_settings = [
        name
        for name, value in required_supabase_storage_settings.items()
        if not value
    ]

    if missing_supabase_storage_settings:
        raise ImproperlyConfigured(
            "Supabase CoR storage requires: "
            + ", ".join(missing_supabase_storage_settings)
        )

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
for handler_name in ("console", "mail_admins"):
    LOGGING["handlers"][handler_name].setdefault("filters", []).append(
        "redact_verification_tokens"
    )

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
            ],
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"


# Database
# https://docs.djangoproject.com/en/5.2/ref/settings/#databases

DATABASE_ENGINE = os.getenv("DATABASE_ENGINE", "sqlite").strip().lower()

if DATABASE_ENGINE == "postgresql":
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
    is_local_postgres_host = postgres_host.lower() in {
        "localhost",
        "127.0.0.1",
        "::1",
    }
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

    postgres_options = {}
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

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "static"]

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
