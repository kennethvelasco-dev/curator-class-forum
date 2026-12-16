# Deployment Guide — Curator Class Forum

**Purpose:** Technical guide for deploying the existing Curator application to the already-established Render web service and Supabase project. This is the primary technical deployment guide. Detailed operational procedures, safety requirements, and evidence recording live in [`docs/production-deployment-runbook.md`](docs/production-deployment-runbook.md) (Issue #50 runbook). Do not duplicate that runbook here; link to it for step-by-step operational detail.

**Scope:** Deployment only. This document does not cover administrator workflows (see [`docs/ADMIN_GUIDE.md`](docs/ADMIN_GUIDE.md)) or student/officer usage (see [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md)).

---

## 1. Prerequisites

### Python / runtime
- Python 3.10+ (the workspace pins `PYTHON_VERSION=3.14.10` in `render.yaml` for Render)
- `pip` and a virtual environment (`.venv` locally)
- The project dependencies in `requirements.txt`:
  - Django `>=5.2,<5.3`
  - `dj-database-url>=2.3,<3.0`
  - `python-dotenv>=1.0,<2.0`
  - `pypdf>=6.21.4,<7.0`
  - `psycopg[binary]>=3.2,<4.0`
  - `django-storages[s3]==1.14.6`
  - `whitenoise>=6.9,<7.0`
  - `gunicorn>=23,<24`

### Existing infrastructure (reuse, do not create)
- **Existing Render web service** named `curator-class-forum` (already connected to GitHub). Do not create a second Render service.
- **Existing Supabase project** providing PostgreSQL and a private CoR Storage bucket. Do not create a second Supabase project.

### Required access
- Render Dashboard access for the `curator-class-forum` service (environment variables, secret files, start/build commands, deploy triggers)
- Supabase project access (PostgreSQL connection settings, CA certificate, private CoR bucket)
- A trusted local machine from which to run manual migrations against Supabase PostgreSQL (Render Free has no Shell/one-off jobs)

## 2. Environment configuration

Configuration is loaded from environment variables via `python-dotenv` from a local `.env` file. Values in `.env` take precedence over code defaults. Never commit `.env`, credentials, or secret values.

### Django secret key and debug mode

| Variable | Default | Behavior |
|---|---|---|
| `DJANGO_SECRET_KEY` | Local development-only key | Django secret key. Required when `DJANGO_DEBUG=False`; startup raises `ValueError` if missing in production mode. |
| `DJANGO_DEBUG` | `True` | Enables Django debug mode. Set to `False` in production. When `False`, the console email backend is rejected, secure cookies/HSTS/SSL redirect are enabled, and WhiteNoise middleware is inserted. |

### Allowed hosts and CSRF trusted origins

| Variable | Default | Behavior |
|---|---|---|
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated allowed host names. In production, set to the deployed Render hostname only. |
| `CSRF_TRUSTED_ORIGINS` | `""` (empty) | Comma-separated trusted origins. In production, set to `https://<render-hostname>`. |
| `DJANGO_TRUST_PROXY_SSL_HEADER` | `False` | When `True`, Django sets `SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")`. Required on Render where TLS is terminated at the proxy. Only enable when the app is reachable through Render's trusted proxy and direct requests cannot spoof that header. |

### Database configuration

| Variable | Default | Behavior |
|---|---|---|
| `DATABASE_ENGINE` | `sqlite` | Database backend. Set to `postgresql` to use PostgreSQL. |
| `DATABASE_URL` | Unset | PostgreSQL connection URL (`postgres://` or `postgresql://`). When set, takes precedence over `DATABASE_ENGINE` and the individual `POSTGRES_*` values. URL-encode special characters in username/password. |
| `POSTGRES_DB` | `curator_forum` | PostgreSQL application database name (used when `DATABASE_ENGINE=postgresql` without `DATABASE_URL`). |
| `POSTGRES_USER` | `curator_dev` | PostgreSQL user. |
| `POSTGRES_PASSWORD` | Empty | PostgreSQL password. Keep private and out of Git. |
| `POSTGRES_HOST` | `127.0.0.1` | PostgreSQL server host. |
| `POSTGRES_PORT` | `5432` | PostgreSQL server port. |
| `POSTGRES_TEST_DB` | `curator_forum_test` | Test database name used by `config.settings`; must differ from the application database. |

`DATABASE_URL` overrides `DATABASE_ENGINE` and all individual `POSTGRES_*` connection values. The individual `POSTGRES_*` values are only consulted when `DATABASE_URL` is unset and `DATABASE_ENGINE=postgresql`.

### PostgreSQL SSL configuration

| Variable | Default | Behavior |
|---|---|---|
| `POSTGRES_SSLMODE` | `verify-full` for remote hosts; unset for loopback | Explicit PostgreSQL TLS mode. Remote production connections require `verify-full` when `DJANGO_DEBUG=False`; weaker modes are rejected. |
| `POSTGRES_SSLROOTCERT` | Unset | Optional path to the CA certificate used by psycopg for certificate validation. On Render, set to `/etc/secrets/supabase-postgres-ca.pem` (Render Secret File mounted at runtime). |

Remote PostgreSQL connections default to `sslmode=verify-full`. For a private or self-managed server, provide the trusted CA certificate path with `POSTGRES_SSLROOTCERT`; psycopg uses it for certificate validation. Loopback hosts (`localhost`, `127.0.0.1`, `::1`) do not require certificate verification by default. When `DJANGO_DEBUG=False`, remote PostgreSQL requires full hostname and certificate verification; weaker modes are rejected.

### Supabase PostgreSQL connection

**`DATABASE_URL` versus individual `POSTGRES_*` settings:**

- If `DATABASE_URL` is set, Django parses it with `dj_database_url.parse()` and uses it as the sole database source. The individual `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT` values are ignored.
- If `DATABASE_URL` is unset and `DATABASE_ENGINE=postgresql`, Django builds the connection from the individual `POSTGRES_*` variables.
- `POSTGRES_SSLMODE` and `POSTGRES_SSLROOTCERT` override corresponding URL query options when explicitly set.

**Session Pooler:** For a persistent Render Django service using Supabase PostgreSQL, prefer the Supabase Session Pooler URL (not transaction pooling). Confirm the Session Pooler endpoint is reachable from Render's network before deployment. This is a planning consideration documented in `render.yaml` and `.env.example`; the application itself does not distinguish pooler types.

### Safe database connection verification

Before running migrations against Supabase, verify the effective connection identity from a trusted local machine with production settings configured (never commit `.env`):

1. Confirm `DATABASE_URL` (or the `POSTGRES_*` values) resolves to PostgreSQL, not SQLite.
2. Confirm the host, database name, and Supabase project reference match the recorded production identity. The project reference can be derived from the pooler username (`postgres.<project-ref>` portion before `.pooler.supabase.com`).
3. Confirm `sslmode=verify-full` and the intended CA certificate path.
4. Establish an actual database connection and print only the connected database name and SSL status (do not print passwords or the full connection URI).

A successful `migrate` command alone does not prove certificate verification occurred. Use a separate Django connection check.

### Manual migration considerations

- Render Free does **not** support pre-deploy commands. Migrations are **not** run by Render automatically.
- Apply migrations manually from a trusted operator machine against Supabase PostgreSQL, following the backup → plan → rehearse → migrate procedure in [`docs/production-deployment-runbook.md`](docs/production-deployment-runbook.md) (section 5).

### SMTP configuration

| Variable | Default | Behavior |
|---|---|---|
| `EMAIL_BACKEND` | `django.core.mail.backends.console.EmailBackend` | Django email backend. The console backend prints verification messages to the runserver console and is **rejected** when `DJANGO_DEBUG=False`. Production requires a non-console backend such as `django.core.mail.backends.smtp.EmailBackend`. |
| `EMAIL_HOST` | Empty | SMTP host. Required in production when using the SMTP backend. |
| `EMAIL_PORT` | `587` | SMTP port. Finite positive value. On Render Free, ports 25, 465, and 587 are blocked; set a provider-supported reachable port only after verification. |
| `EMAIL_HOST_USER` | Empty | SMTP username. |
| `EMAIL_HOST_PASSWORD` | Empty | SMTP password. Keep private and out of Git. |
| `EMAIL_USE_TLS` | `True` | Whether SMTP uses TLS (STARTTLS submission). |
| `EMAIL_TIMEOUT` | `10` | Finite SMTP connection timeout in seconds. |
| `DEFAULT_FROM_EMAIL` | `Curator <noreply@localhost>` | Sender address for verification messages. |

**Production restrictions (from the Issue #50 runbook):**
- Render Free blocks outbound SMTP on ports 25, 465, and 587. Least-disruptive options: keep the existing SMTP provider and set `EMAIL_PORT` only to a port that provider documents and that is reachable from Free Render (verify with a real send), use the provider's HTTPS API (requires code/dependency change and separate approval), or upgrade the Render instance.
- Do not hardcode port 2525 in `render.yaml` as a guaranteed working value.
- Sender identity must be verified with the SMTP provider until a real message is received.
- A successful Django configuration check is **not** proof of delivery. Require actual inbox receipt.

**How to verify actual delivery:** Register a test account with an institutional email and confirm the verification email arrives in the inbox (or spam folder), and that the verification link succeeds. Record this as evidence.

### CoR storage configuration

| Variable | Default | Behavior |
|---|---|---|
| `PRIVATE_COR_STORAGE_BACKEND` | `filesystem` | `filesystem` (default) or `supabase_s3`. Selects the backend for **new uploads only**. Existing records route by their stored prefix (`fs:` or `s3:`) without silent cross-backend fallback. |
| `PRIVATE_COR_STORAGE_ROOT` | `../private_cor_storage` (development, relative to project root) | Private CoR storage path for the filesystem backend. Relative paths resolve against the project root. Required when `DJANGO_DEBUG=False` and the backend is filesystem or legacy bare FS refs are enabled. Production requires an explicit value pointing to a persistent directory outside the repository and every web-server document root. |
| `PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS` | `False` | When `True`, routes legacy bare UUID references (no `fs:`/`s3:` prefix) to filesystem storage. Enable only after auditing database provenance (see `docs/cor-storage-operations.md`). |
| `PRIVATE_COR_UPLOADS_ENABLED` | `True` | When `False`, new CoR submissions through `servers:server_request` (POST) and `servers:join_request` (POST) return HTTP 503 without creating records or storage objects. Authorized retrieval continues to work. |

**Supabase S3 backend** (`PRIVATE_COR_STORAGE_BACKEND=supabase_s3`) requires:
- `SUPABASE_COR_BUCKET` — exact name of the private Supabase Storage bucket
- `SUPABASE_S3_ENDPOINT` — HTTPS Supabase S3-compatible endpoint (no credentials/query/fragment)
- `SUPABASE_S3_REGION` — Supabase project region
- `SUPABASE_S3_ACCESS_KEY_ID` — S3 access key
- `SUPABASE_S3_SECRET_ACCESS_KEY` — S3 secret key

Optional bounded timeout/retry overrides:
- `SUPABASE_S3_CONNECT_TIMEOUT` (default 3, range 1–30)
- `SUPABASE_S3_READ_TIMEOUT` (default 5, range 1–30)
- `SUPABASE_S3_MAX_ATTEMPTS` (default 2, range 1–3)
- `SUPABASE_S3_DOWNLOAD_ATTEMPTS` (default 1, range 1–3)

**Security requirements:** The Supabase bucket must remain **private** (no public-read ACL or public bucket policy). CoR downloads occur exclusively through authorized Django views (`servers:server_request_cor` for active staff, `servers:join_request_cor` for the server's active President). The storage backend's `.url()` raises `ValueError`, preventing the application from generating public URLs — but bucket privacy must be verified independently in the Supabase dashboard.

### Static-file configuration

| Setting | Value | Behavior |
|---|---|---|
| `STATIC_URL` | `/static/` | URL prefix for static files. |
| `STATICFILES_DIRS` | `BASE_DIR / "static"` | Additional static file directories. |
| `STATIC_ROOT` | `BASE_DIR / "staticfiles"` | Destination for `collectstatic`. |
| `STORAGES["staticfiles"]` | `CompressedManifestStaticFilesStorage` (production) / `StaticFilesStorage` (debug) | Production uses WhiteNoise's compressed, manifest-hashed storage. |

- **WhiteNoise:** `whitenoise.middleware.WhiteNoiseMiddleware` is inserted after Django's `SecurityMiddleware` when `DJANGO_DEBUG=False`. It serves compressed, manifest-hashed static assets.
- **collectstatic:** Run `python manage.py collectstatic --noinput` during the build (the `render.yaml` build command includes it). This collects static files into `staticfiles/`.
- **Production behavior:** Static files are served by WhiteNoise from `staticfiles/`. Do not rely on Django's development static-file serving in production.
- **Deployment checks:** Run `python manage.py check --settings=config.settings_test` and `python manage.py makemigrations --check --dry-run --settings=config.settings_test` before deploying. Confirm static assets return HTTP 200 with the correct content type over HTTPS after deployment.

---

## 3. Deployment procedure

Deploy the existing application using the already-established Render service and Supabase project. Do not create a second Render service or Supabase project.

1. **Audit the existing service** (Issue #50 runbook section 0): Open the Render Dashboard for `curator-class-forum` and record the service name, environment, runtime, plan, region, deployment branch, auto-deploy setting, build/start commands, current deployed commit SHA, and which environment variable names are present.
2. **Complete the legacy CoR storage audit** (`docs/cor-storage-operations.md` and runbook section 3) before changing `PRIVATE_COR_STORAGE_BACKEND` or enabling `supabase_s3`.
3. **Configure environment variables** in the Render Dashboard (names only — never paste values into tickets or the repository):
   - `DJANGO_DEBUG=False`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `DJANGO_TRUST_PROXY_SSL_HEADER=True`
   - `DATABASE_ENGINE=postgresql`, `DATABASE_URL` (or discrete `POSTGRES_*`), `POSTGRES_SSLMODE=verify-full`, `POSTGRES_SSLROOTCERT=/etc/secrets/supabase-postgres-ca.pem`
   - CoR storage variables (preserve existing backend value until the audit is complete and a backend change is approved)
   - `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `EMAIL_USE_TLS=True`, `DEFAULT_FROM_EMAIL`
4. **Apply migrations manually** from a trusted local machine against Supabase PostgreSQL (Render Free runs no pre-deploy commands). Follow the serialization, backup, cutoff, rehearsal, and verification procedure in [`docs/production-deployment-runbook.md`](docs/production-deployment-runbook.md) section 5.
5. **Align the Render start command** when intentionally changing it:
   ```
   gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 150 config.wsgi:application
   ```
6. **Build command:** `pip install -r requirements.txt && python manage.py collectstatic --noinput`
7. **Deploy the target commit**; record the deployed SHA and timestamp (Asia/Manila).
8. **Confirm the process comes up** in Render logs (no secret values).
9. **Complete the smoke test record** (`docs/production-smoke-test-record.md`) with real URLs, SHAs, and evidence.

---

## 4. Verification and troubleshooting

### Practical checks
- `python manage.py check --settings=config.settings_test`
- `python manage.py makemigrations --check --dry-run --settings=config.settings_test`
- `python manage.py test --settings=config.settings_test` (focused or full suite)
- Open the deployed URL over HTTPS and confirm the homepage and login/register pages load with a valid TLS certificate
- Confirm HTTP→HTTPS redirect, HSTS header, secure cookies, and static assets (CSS/JS) returning HTTP 200
- Confirm database connectivity (app serves DB-backed pages, no SSL errors in logs)
- Register a test institutional email and confirm the verification email is received and the link succeeds

### Linked references
- [`docs/production-deployment-runbook.md`](docs/production-deployment-runbook.md) — Issue #50 operational runbook: existing-service audit, provider constraints, CoR storage audit, environment variables, migrations, application deploy, email on Free Render, static files/HTTPS/security, CoR private storage, backups, local checks, after-deploy acceptance gate.
- [`docs/sprint4-staging-runbook.md`](docs/sprint4-staging-runbook.md) — staging residual checklist, Supabase CA certificate procedure, announcement migration compatibility, CA verification evidence, staging smoke test.
- [`docs/cor-storage-operations.md`](docs/cor-storage-operations.md) — CoR storage contract, backend configuration, private bucket requirements, timeouts/retries, legacy-reference audit, backend switching and rollback.
- [`docs/production-smoke-test-record.md`](docs/production-smoke-test-record.md) — evidence template for post-deploy verification.
- [`docs/database-schema.md`](docs/database-schema.md) — implemented and planned database entities.

### Free-tier limitations (disclosed)
- Render Free web services cannot run pre-deploy commands; migrations are manual.
- Render Free blocks outbound SMTP on ports 25, 465, and 587.
- Render Free web services spin down after ~15 minutes idle; expect cold-start latency.
- Render Free has no Shell/SSH/one-off jobs; admin and maintenance commands run from a trusted local machine.
- Render Free filesystem is ephemeral; no persistent disk. CoR files stored only on the Render instance are lost on redeploy/restart/spin-down. Durable private storage must be verified before accepting new CoR uploads.
- Rollbacks are limited to the two most recent deploys on Free.
- Free instances are not intended for production use; disclose to reviewers/instructors.
- A complete mutation cutoff and verified backup are required before production migrations. The repository does not currently provide a tested complete mutation cutoff; document any blocker rather than inventing one.