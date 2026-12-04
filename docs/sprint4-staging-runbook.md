# Sprint 4 Staging Runbook — residual checklist

Private CoR storage backends (filesystem + Supabase S3) are already implemented
on baseline `95015ed`. This residual checklist covers host deployment only.

## External verification (not claimed by code patches)

1. Staging URL and revision recorded
2. PostgreSQL migrations applied
3. Static assets load with `DJANGO_DEBUG=False` (WhiteNoise)
4. CoR remains private; no public URL
5. SMTP non-console backend delivers mail
6. Secrets not present in the repository
7. HTTPS / proxy headers verified

Keep Issue #44 open until the external checklist is completed against a real host.

## Sprint 4 implementation verification

The following local implementation checks are available without live credentials:

- Django system check with default SQLite settings
- Migration consistency check with default SQLite settings
- Static collection with `DJANGO_DEBUG=False` and the production manifest storage backend
- Private CoR storage unit/integration tests under `config.settings_test`

The notification center, badge, history, and secure read endpoint are implemented
in the repository. Live Supabase, SMTP, and Render acceptance criteria remain
blocked until credentials and host access are available.

## Render environment variables

- `DATABASE_URL`: PostgreSQL URL, for example
  `postgresql://USER:PASSWORD@HOST:5432/DATABASE?sslmode=verify-full`.
  URL-encode special characters in the username/password. When set, it takes
  precedence over `DATABASE_ENGINE` and the `POSTGRES_DB`, `POSTGRES_USER`,
  `POSTGRES_PASSWORD`, `POSTGRES_HOST`, and `POSTGRES_PORT` connection values.
  `POSTGRES_SSLMODE` and `POSTGRES_SSLROOTCERT` remain optional TLS overrides.
  Remote connections default to `sslmode=verify-full`; production rejects
  weaker modes.
- For this persistent Django web service, prefer Supabase Session Pooler rather
  than assuming transaction pooling. Confirm the selected pooler endpoint is
  reachable from Render's network before deployment.
- `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`
- `PRIVATE_COR_STORAGE_BACKEND=supabase_s3`
- `SUPABASE_COR_BUCKET`: exact name of the private Supabase Storage bucket
- `SUPABASE_S3_ENDPOINT`: HTTPS Supabase S3-compatible endpoint
- `SUPABASE_S3_REGION`: Supabase project region
- `SUPABASE_S3_ACCESS_KEY_ID`, `SUPABASE_S3_SECRET_ACCESS_KEY`: S3 credentials
- `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`
- `EMAIL_HOST`, `EMAIL_PORT=587`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`
- `EMAIL_USE_TLS=True`, `DEFAULT_FROM_EMAIL`

Store credentials only in the hosting provider's environment configuration. Do not commit them.

`requirements.txt` installs Gunicorn and WhiteNoise. Render binds Gunicorn to
`0.0.0.0:$PORT` and serves `config.wsgi:application`; production settings enable
WhiteNoise after Django's security middleware and collect compressed,
manifest-hashed assets into `staticfiles/`. Local `DEBUG=True` keeps Django's
regular static-file storage and does not add WhiteNoise middleware.

## Staging smoke test

After Render has created the service and the owner has supplied the variables
above, verify the deployed revision rather than a local build:

1. Open the staging URL over HTTPS and confirm the account login/register pages
   load with a valid TLS certificate.
2. Confirm `/admin/` and protected account routes redirect or reject as
   expected while `SECURE_SSL_REDIRECT=True`.
3. Confirm the deploy logs show `python manage.py migrate --noinput` completing
   with no migration errors.
4. Register a test account and confirm `DEFAULT_FROM_EMAIL`/SMTP delivers a
   verification email to the inbox and that the verification link succeeds.
5. Create a server/join request while signed in, upload a masked test PDF, and
   confirm the stored reference is under private Supabase storage.
6. Approve or reject the request. Confirm the PDF is deleted immediately and
   that direct object URLs and unauthenticated requests cannot expose the CoR.
7. Confirm static CSS/JavaScript assets return `200` over HTTPS with the
   expected MIME type and cache headers.
8. Confirm the notification bell/badge, summary endpoint, inbox, open action,
   mark-read action, and unread count work for one account and do not expose
   another account's notification.
9. Record the staging URL, deployed commit SHA, migration timestamp, test
   account outcome, and SMTP/CoR/storage verification owner.

Do not mark Issue #44 complete until all owner-dependent external checks have
been executed and recorded against a real staging host.
