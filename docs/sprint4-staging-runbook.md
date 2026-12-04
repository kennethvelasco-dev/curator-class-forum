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
  `POSTGRES_SSLMODE` and `POSTGRES_SSLROOTCERT` override corresponding URL
  query options. Remote connections default to `sslmode=verify-full`;
  production rejects weaker modes. Parsed URL connections use a finite
  `connect_timeout` of 10 seconds unless the URL specifies a positive integer.
- For this persistent Django web service, prefer Supabase Session Pooler rather
  than assuming transaction pooling. Confirm the selected pooler endpoint is
  reachable from Render's network before deployment.
- `POSTGRES_SSLROOTCERT=/etc/secrets/supabase-postgres-ca.pem` points to the
  Supabase PostgreSQL CA Secret File provisioned in the Render Dashboard.
- `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`
- `PRIVATE_COR_STORAGE_BACKEND=supabase_s3`
- `SUPABASE_COR_BUCKET`: exact name of the private Supabase Storage bucket
- `SUPABASE_S3_ENDPOINT`: HTTPS Supabase S3-compatible endpoint
- `SUPABASE_S3_REGION`: Supabase project region
- `SUPABASE_S3_ACCESS_KEY_ID`, `SUPABASE_S3_SECRET_ACCESS_KEY`: S3 credentials
- `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`
- `EMAIL_HOST`, `EMAIL_PORT=587`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`
- `EMAIL_USE_TLS=True`, `DEFAULT_FROM_EMAIL`

Store credentials only in the hosting provider's environment configuration.
Do not commit them.

`requirements.txt` installs Gunicorn and WhiteNoise. Render binds Gunicorn to
`0.0.0.0:$PORT` and serves `config.wsgi:application`; production settings enable
WhiteNoise after Django's security middleware and collect compressed,
manifest-hashed assets into `staticfiles/`. Local `DEBUG=True` keeps Django's
regular static-file storage and does not add WhiteNoise middleware.

## Supabase PostgreSQL CA Secret File

If staging requires the Supabase CA certificate, obtain the CA certificate from
the Supabase project connection settings and add it as a **Secret File** on the
Render web service:

1. In the Render Dashboard, open the service's **Environment** settings and add
   a Secret File named `supabase-postgres-ca.pem`.
2. Paste the CA certificate PEM contents into that Secret File. Do not add the
   certificate to the repository or an environment-variable value.
3. Configure `POSTGRES_SSLROOTCERT` as
   `/etc/secrets/supabase-postgres-ca.pem`. `render.yaml` supplies this path.
   The same setting is used by the web process and the pre-deploy migration.
4. The pre-deploy command first checks that the CA file is readable, then runs
   migrations. Render runs that command on a separate instance from the running
   service, so this check confirms the Secret File is mounted in that instance;
   if it is not readable, deployment fails before migration rather than
   continuing without the configured CA.

Keep PostgreSQL `sslmode=verify-full` enabled. Do not replace it with `require`
or disable certificate verification to work around CA provisioning errors.

## Announcement migration deployment compatibility

`announcements.0002_remove_announcement_server_and_more` removes the
`Announcement.server` column and makes `event_date` and `event_time` non-null.
The preceding application release uses `Announcement.server` in its model and
create workflow, and permits missing event dates/times. Therefore the old
release is not compatible with the schema after this migration. Render's
pre-deploy command runs before the new release starts while the previous
service can still be active; an ordinary zero-downtime rollout must not run this
migration while old workers are serving requests.

For the first deployment that applies this migration, use a planned maintenance
window: stop or drain all old application workers before the migration starts,
confirm existing announcement rows satisfy the migration's server/channel and
required-schedule checks, take a database backup, run the migration, and start
only the new release after it succeeds. Confirm the Render deployment procedure
actually prevents old workers from serving during the migration; the pre-deploy
command by itself does not provide that guarantee. If the deployment cannot
quiesce the old workers, defer the migration and deployment.

A future zero-downtime schema change should use a separate expand/contract
sequence: introduce compatible nullable/new fields and dual-compatible code,
backfill and validate data, switch all workers to the new representation, then
remove old fields and tighten constraints in a later migration. Do not rewrite
the already-recorded `0002` migration to simulate that sequence.

## Staging smoke test

After Render has created the service and the owner has supplied the variables
above, verify the deployed revision rather than a local build:

1. Open the staging URL over HTTPS and confirm the account login/register pages
   load with a valid TLS certificate.
2. Confirm `/admin/` and protected account routes redirect or reject as
   expected while `SECURE_SSL_REDIRECT=True`.
3. Confirm the deployment followed the maintenance-window procedure above and
   the deploy logs show the CA readability check and migrations completing
   without errors.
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
