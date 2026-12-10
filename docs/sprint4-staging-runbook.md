# Sprint 4 Staging Runbook — residual checklist

Private CoR storage backends (filesystem + Supabase S3) are already implemented
on baseline `95015ed`. This residual checklist covers host deployment only.

Before enabling Supabase CoR storage, complete the read-only legacy-reference
audit in [docs/cor-storage-operations.md](./cor-storage-operations.md) against
the target database and verify the provenance of any bare references. Keep the
filesystem storage root mounted and accessible for reads and deletions while
any `fs:` or verified legacy filesystem references remain. Switching the
backend changes the destination for new uploads; it does not migrate or make
existing filesystem references available from Supabase.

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

- `PYTHON_VERSION=3.14.10` selects the maintained Render-supported runtime
  pinned by `render.yaml`.
- `DATABASE_URL`: PostgreSQL URL, for example
  `postgresql://USER:PASSWORD@HOST:5432/DATABASE?sslmode=verify-full`.
  URL-encode special characters in the username/password. When set, it takes
  precedence over `DATABASE_ENGINE` and the `POSTGRES_DB`, `POSTGRES_USER`,
  `POSTGRES_PASSWORD`, `POSTGRES_HOST`, and `POSTGRES_PORT` connection values.
  `POSTGRES_SSLMODE` and `POSTGRES_SSLROOTCERT` override corresponding URL
  query options. Remote connections default to `sslmode=verify-full`;
  production rejects weaker modes. Parsed URL connections use a finite
  `connect_timeout` of 10 seconds by default. `POSTGRES_CONNECT_TIMEOUT`
  overrides the URL query value and applies to either URL or individual
  PostgreSQL settings; it must be an integer from 1 to 60 seconds. A URL's
  `connect_timeout` query value is also accepted within that range.
- For this persistent Django web service, prefer Supabase Session Pooler rather
  than assuming transaction pooling. Confirm the selected pooler endpoint is
  reachable from Render's network before deployment.
- `POSTGRES_SSLROOTCERT=/etc/secrets/supabase-postgres-ca.pem` points to the
  Supabase PostgreSQL CA Secret File provisioned in the Render Dashboard.
- `POSTGRES_SSLMODE=verify-full` explicitly enforces full PostgreSQL
  certificate and hostname verification.
- `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`
- `DJANGO_TRUST_PROXY_SSL_HEADER=True` explicitly trusts Render's
  `X-Forwarded-Proto` header. Only enable this when the app is reachable through
  Render's trusted proxy and direct requests cannot spoof or bypass that proxy.
- `PRIVATE_COR_STORAGE_BACKEND` — preserve the existing configured backend until the legacy CoR filesystem-reference audit is complete and the migration decision is approved. Only set this to `supabase_s3` after all existing filesystem references have been accounted for; switching backends does not migrate existing files.
- `SUPABASE_COR_BUCKET`: exact name of the private Supabase Storage bucket
- `SUPABASE_S3_ENDPOINT`: HTTPS Supabase S3-compatible endpoint
- `SUPABASE_S3_REGION`: Supabase project region
- `SUPABASE_S3_ACCESS_KEY_ID`, `SUPABASE_S3_SECRET_ACCESS_KEY`: S3 credentials
- `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`
- `EMAIL_HOST`, `EMAIL_PORT` (587 commonly used locally; on Render Free ports 25/465/587 are blocked—set a provider-supported reachable port only after verification), `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`
- `EMAIL_USE_TLS=True`, `DEFAULT_FROM_EMAIL`

Store credentials only in the hosting provider's environment configuration.
Do not commit them.

`requirements.txt` installs Gunicorn and WhiteNoise. Render binds Gunicorn to
`0.0.0.0:$PORT`, serves `config.wsgi:application`, and sets its worker timeout
to 150 seconds; this is not a guaranteed end-to-end request deadline.
Production settings enable WhiteNoise after Django's security
middleware and collect compressed, manifest-hashed assets into `staticfiles/`.
Local `DEBUG=True` keeps Django's regular static-file storage and does not add
WhiteNoise middleware.

Render terminates TLS at its proxy and forwards the original scheme in
`X-Forwarded-Proto`; this service explicitly opts in through
`DJANGO_TRUST_PROXY_SSL_HEADER=True`. Verify the proxy boundary and forwarded
header behavior for the deployed service before relying on proxy-derived HTTPS
security checks.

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
   The same environment variable and mounted Secret File are required by both
   the web service and Render's pre-deploy command.
4. The pre-deploy command fails unless the configured path is non-empty,
   readable, and contains a PEM certificate marker; it then runs migrations.
   Render runs pre-deploy separately from the web process, so verify the Secret
   File is mounted and readable in that pre-deploy environment too. The
   migration's PostgreSQL connection then verifies the certificate and
   hostname with `sslmode=verify-full`.

Keep PostgreSQL `sslmode=verify-full` enabled. Do not replace it with `require`
or disable certificate verification to work around CA provisioning errors.

## Announcement migration deployment compatibility

The announcement migration sequence preserves the original, shared
`0002_remove_announcement_server_and_more` migration. That migration removes
the legacy `server` field and its physical column, requires schedule fields,
and populates `submission_id`; `0004` subsequently allows valid unscheduled
General and Learning Material announcements. Migration
`0005_announcement_worker_compatibility` then makes `event_date`,
`event_time`, and `submission_id` physically nullable, restores a database-only
legacy `server_id` column, installs subject-channel and synchronization
triggers, and backfills existing compatibility values. The model generates a
UUID for new `submission_id` values while accepting null IDs written by older
workers.

Migration `0006_repair_announcement_compatibility` repeats the repair for
databases that already recorded an earlier version of `0005`. It repairs
physical nullability, reinstalls triggers, then reconciles existing
`server_id` values. On SQLite, a table rebuild may remove triggers attached to
the announcement table; migrations `0005` and `0006` remove dependent triggers
before altering columns and reinstall validation and synchronization triggers
before backfilling. PostgreSQL uses native column alterations and PL/pgSQL
triggers; SQLite verification alone is not evidence of PostgreSQL behavior.
Both migrations support SQLite and PostgreSQL only.

Do not reverse `0005` while any null `submission_id` values exist; its reverse
operation refuses to invent replacement IDs. A code rollback should normally
retain the expanded schema and compatibility triggers. The `0004` reverse
guard also remains conservative for databases whose historical pre-`0004`
schema required schedule values; do not bypass it or invent dates/times during
rollback.

Do not drop the compatibility `server_id` column or make
`submission_id` database-non-null as part of this deployment. A future contract
migration would require a separately approved rollout after all older workers
and rollback releases are retired; it should backfill and validate data before
tightening constraints or removing the shadow column.

Render's pre-deploy command does not stop or drain old application workers.
Before rollout, compare the deployed release with the database migration state
and confirm the actual old worker version is compatible with the expanded
schema. If repairing a database whose old workers are already failing because
the previous migration removed `server_id`, use the hosting provider's
documented procedure to stop/drain those workers before deploying the repair;
the presence of migration notes or a successful pre-deploy command is not
proof that workers stopped. Take a database backup, apply the migration, then
verify that both the current release and the intended rollback release can
read/write announcements before restoring traffic.

## Staging smoke test

After Render has created the service and the owner has supplied the variables
above, verify the deployed revision rather than a local build:

1. Open the staging URL over HTTPS and confirm the account login/register pages
   load with a valid TLS certificate.
2. Confirm `/admin/` and protected account routes redirect or reject as
   expected while `SECURE_SSL_REDIRECT=True`.
3. Confirm the deployed worker version was verified compatible with the
   expanded announcement schema (or was stopped/drained for a legacy-schema
   repair), and that deploy logs show the CA check and migrations completing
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
9. Verify the actual Render upstream HTTP request timeout exceeds the observed
   slow CoR upload-failure-and-cleanup path; Gunicorn's 150-second worker
   timeout is not an end-to-end deadline. See the CoR storage operations
   runbook for the planning assumptions and remaining risk.
10. Record the staging URL, deployed commit SHA, migration timestamp, test
    account outcome, and SMTP/CoR/storage verification owner.

Do not mark Issue #44 complete until all owner-dependent external checks have
been executed and recorded against a real staging host.


## Production follow-on (Issue #50)

Production hosting on the existing Render service `curator-class-forum` is
documented in [production-deployment-runbook.md](./production-deployment-runbook.md).
That runbook starts with an **existing-service audit**, carries forward the
legacy CoR filesystem audit from this document and
[cor-storage-operations.md](./cor-storage-operations.md), uses manual migrations
on Render Free (pre-deploy commands require paid instances), and records live
evidence in [production-smoke-test-record.md](./production-smoke-test-record.md).

Render Free blocks outbound SMTP on ports 25, 465, and 587. Production email
must use a provider-supported reachable port or an HTTPS API, and must be
verified by actual message receipt—not by configuration alone. Render Free
filesystems are ephemeral; do not rely on local CoR files without durable
storage and a completed legacy-reference audit.
