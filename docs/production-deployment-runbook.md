# Production Deployment Runbook (Issue #50)

**Baseline:** `origin/dev` @ `0b459e92d3b78002242e2b343c6200bc43f338c5`
**Service:** existing Render web service `curator-class-forum`
**Database / storage:** existing Supabase project (PostgreSQL + private CoR bucket)

This runbook **reuses** the existing Render service and Supabase project.
It does **not** instruct you to create another service, database, bucket, or GitHub connection.

**Configuration is not a verified deployment.** Do not treat merge of this documentation as proof that production is live, that SMTP delivers, or that smoke tests passed.

Evidence labels:

| Label | Meaning |
| --- | --- |
| **[Docs]** | From official provider documentation (checked December 2026) |
| **[Repo]** | Verified in this repository at the baseline SHA above |
| **[Dashboard]** | Must be confirmed in the existing Render / Supabase console |
| **[Unverified]** | Requires live evidence; do not assume success |

Never paste secret values, passwords, API keys, private keys, or full database URLs into tickets, chat, or the repository.

---

## 0. Existing-service audit (do this first)

Open the Render Dashboard for service **`curator-class-forum`** and record:

| Check | Status (Already configured / Needs verification / Needs modification / Not completed) | Notes (no secrets) |
| --- | --- | --- |
| Service exists and name is `curator-class-forum` | | |
| Environment = Production | | |
| Runtime = Python 3 | | |
| Plan (Free vs paid) | | |
| Region (expect Singapore if previously chosen) | | |
| Deployment branch (expect `dev`) | | |
| Auto Deploy on/off | | |
| Root directory blank | | |
| Build command | | |
| Start command | | |
| Pre-deploy command present? (Free cannot run it) **[Docs]** | | |
| Current deployed commit SHA (if any deploy exists) | | |
| Last deploy status / timestamp (Asia/Manila) | | |
| Env var **names** present (not values): `DATABASE_URL`, `POSTGRES_SSLROOTCERT`, `DJANGO_SECRET_KEY`, `DJANGO_ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, CoR `SUPABASE_*`, `EMAIL_*`, `PRIVATE_COR_*` | | |
| Secret File `supabase-postgres-ca.pem` present | | |

**Do not** create a second Render service or second Supabase project.
**Do not** silently overwrite working dashboard values when applying Blueprint changes—diff first.

Blueprint (`render.yaml`) documents intended repository configuration. An existing dashboard service keeps its own settings until you intentionally sync or edit them **[Docs]**.

---

## 1. Provider constraints that shape this procedure

| Constraint | Consequence | Source |
| --- | --- | --- |
| Pre-deploy commands require a **paid** instance type | Free service: no `preDeployCommand`; migrations are manual | [Docs] render.com/docs/deploys |
| Free web services block outbound SMTP on **25, 465, 587** | Configure a provider-supported port that is not blocked, or use an HTTPS email API; or upgrade | [Docs] render.com/docs/free |
| Free web services spin down after ~15 minutes idle (~1 minute wake) | Warm before demos; expect cold-start latency | [Docs] render.com/docs/free |
| No Shell / SSH / one-off jobs on Free | Admin and maintenance commands run from a trusted local machine against Supabase | [Docs] render.com/docs/free |
| Free filesystem is **ephemeral**; no persistent disk on Free web services | Local `PRIVATE_COR_STORAGE_ROOT` files do not survive redeploy or spin-down | [Docs] render.com/docs/free |
| Rollbacks limited to the two most recent deploys on Free | Record known-good commit SHAs | [Docs] render.com/docs/free |
| Free instances are not intended for production use | Disclose to reviewers / instructor | [Docs] render.com/docs/free |
| Supabase free projects can pause; free Render Postgres is **not** used | Keep using existing Supabase PostgreSQL | [Repo] |

---

## 2. Architecture (unchanged)

- One existing Render Django web service
- Existing Supabase PostgreSQL (`DATABASE_ENGINE=postgresql`, `sslmode=verify-full`) **[Repo]**
- Existing private Supabase S3-compatible CoR bucket (no public URLs) **[Repo]**
- No Render PostgreSQL, Redis, Celery, or cron service

TLS for PostgreSQL: keep `POSTGRES_SSLMODE=verify-full` and `POSTGRES_SSLROOTCERT` pointing at the Render Secret File. Do not weaken certificate verification **[Repo]** `config/settings.py`.

Prefer the **Supabase Session Pooler** URL if that is what the service already uses; confirm reachability from Render without printing the URL **[Repo]** `.env.example`.

---

## 3. Legacy CoR storage audit (mandatory before production acceptance)

Carry forward the staging rules in `docs/sprint4-staging-runbook.md` and `docs/cor-storage-operations.md` **[Repo]**.

### 3.1 Facts

- Switching `PRIVATE_COR_STORAGE_BACKEND` to `supabase_s3` changes the destination for **new** uploads only. It does **not** migrate existing files or rewrite stored references.
- Database rows may still contain `fs:` prefixes, bare filesystem keys, or mixed provenance.
- `PRIVATE_COR_STORAGE_ROOT` is the local/private filesystem root for `fs:` and (when enabled) legacy bare filesystem references.
- `PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS` may be required temporarily when bare references have verified filesystem provenance (Case B in cor-storage-operations).
- Render Free has an **ephemeral** filesystem and does **not** provide a persistent disk **[Docs]**. Any CoR objects that exist only under a local `PRIVATE_COR_STORAGE_ROOT` on the web service are lost on redeploy, restart, or spin-down (Case E: treat as potential data loss; do not claim recoverability).

### 3.2 Required audit (read-only first)

Against the **target** database (production Supabase), complete the legacy-reference audit documented in `docs/cor-storage-operations.md`:

1. Inventory non-empty CoR storage references (`fs:`, `s3:`, bare).
2. Confirm whether any live files remain under a durable `PRIVATE_COR_STORAGE_ROOT` **outside** the Render Free instance (operator-controlled offline storage), or only existed on ephemeral disk.
3. Classify cases A–E per cor-storage-operations.
4. Keep filesystem root available for reads/deletions while any `fs:` or verified legacy bare references remain pending review/cleanup.
5. Do **not** enable `supabase_s3` as the sole backend for production acceptance while unresolved filesystem-only references would break downloads/deletions.
6. Before any deployment that could discard the running instance's local files,
   create a **non-destructive** inventory of database references and storage
   objects. Record the reference, backend, object existence, size, and
   verification status without deleting or overwriting an original.
7. Identify objects that exist only on the running Render instance. Do not
   assume that a database reference proves that its object exists.
8. Copy every instance-only object to durable storage outside the Render Free
   instance. Preserve the original object during this copy; never move, delete,
   or overwrite it as part of inventory or preservation.
9. Verify each preserved object can be retrieved from durable storage and
   matches its database reference by an immutable identifier such as a
   byte-for-byte hash and size. Keep the verification record without exposing
   CoR contents or credentials.
10. If any instance-only object cannot be copied and verified, stop the
    deployment procedure and document the unresolved data-loss risk. Do not
    claim that existing CoRs will survive redeployment without evidence.

**Do not change the existing production `PRIVATE_COR_STORAGE_BACKEND` before completing the legacy CoR filesystem-reference audit.** Do not synchronize a Blueprint that changes the existing backend prematurely. Only change the backend after existing filesystem references have been accounted for and the migration decision has been approved. After any Blueprint synchronization, verify the actual Dashboard value still matches the intended backend.

**Production acceptance is blocked** until existing filesystem references are safely accounted for (migrated with explicit approval, retained on durable storage with correct flags, or confirmed zero).

### 3.3 Durable private storage for new CoR uploads

**During the legacy audit period:** new CoR submissions must not be accepted if durable private storage cannot be verified. There must never be a period in which new uploads silently use ephemeral Render filesystem storage. If `PRIVATE_COR_STORAGE_BACKEND` cannot be confirmed as pointing to durable storage (operator-controlled filesystem outside the Render Free instance, or `supabase_s3` after explicit approval), CoR upload functionality must remain unavailable until durable storage is configured and verified.

**After the legacy CoR filesystem-reference audit is complete:**

- Every new CoR upload must be stored in durable private storage, even when the audit finds zero existing references. Durable private storage means the configured `PRIVATE_COR_STORAGE_BACKEND` destination (filesystem on operator-controlled durable storage outside the Render Free instance, or `supabase_s3` after explicit approval).
- The application must **not** silently fall back to ephemeral Render filesystem storage for new submissions. Render Free has an ephemeral filesystem with no persistent disk; any CoR objects written only to the web service's local `PRIVATE_COR_STORAGE_ROOT` are lost on redeploy, restart, or spin-down.
- Keep the Supabase CoR bucket private and preserve authorization checks. Unauthenticated or unauthorized fetch must fail.
- Do **not** delete legacy storage or change its backend prematurely. Legacy `fs:` or bare references remain readable and deletable through their existing backend until they are explicitly migrated or confirmed accounted for.

Synthetic test PDFs only. Never real student CoRs.

### 3.4 CoR upload cutoff and first-rollout bootstrap

The application supports a configurable upload cutoff through the
`PRIVATE_COR_UPLOADS_ENABLED` setting. The runbook baseline SHA
`0b459e92d3b78002242e2b343c6200bc43f338c5` predates that enforcement code,
so a deployed release from that baseline ignores the setting in both submission
views.

**Configuration setting:**

- `PRIVATE_COR_UPLOADS_ENABLED` — Boolean, defaults to `True`. When set to `False`, new CoR submissions through both `servers:server_request` (POST) and `servers:join_request` (POST) are rejected with a 503 response. CoR retrieval views (`servers:join_request_cor` GET, `servers:server_request_cor` GET) continue to work for authorized verifiers. No model changes or migrations are required.

**First rollout (the deployed SHA may not support the setting):**

1. Record the actual deployed SHA from the Render Dashboard. A live Dashboard
   SHA is required; do not infer it from the repository baseline or a merge.
2. Preserve and verify all existing CoRs using the non-destructive procedure
   in section 3.2 before any potentially destructive deployment.
3. If the deployed SHA predates the enforcement code, establish a real,
   verified control that prevents new uploads **before** deploying the
   enforcement code. The current repository and runbook do not provide such a
   control. `PRIVATE_COR_UPLOADS_ENABLED=False` is ignored by older code, and
   no supported Render maintenance-mode or independent upload cutoff is
   documented here.
4. If no verified control exists, **block the first rollout**. Do not deploy
   enforcement code blindly and do not claim that a local `.env` file
   activates production behavior.
5. If a verified control is established, deploy the compatible enforcement
   code, then apply `PRIVATE_COR_UPLOADS_ENABLED=False` through the actual
   Render production configuration.
6. Trigger the service deployment/restart required by the actual Render
   configuration and wait for deployment completion. Changing an environment
   variable with "Save only" is not evidence that the running service changed.
7. Verify both submission paths return HTTP 503 with the
   "CoR uploads are temporarily disabled" message and create no database
   records or storage objects.
8. Verify authorized retrieval remains available and unauthorized retrieval
   remains denied.
9. Keep the cutoff active through the audit, backup, migration, and recovery
   process.

**Subsequent deployments (enforcement code is already deployed):**

1. Apply `PRIVATE_COR_UPLOADS_ENABLED=False` through the actual Render
   production configuration, not a local `.env` file.
2. Trigger the service deployment/restart required by the actual Render
   configuration and wait for deployment completion.
3. Verify both submission paths return HTTP 503, no records or storage objects
   are created, and authorized retrieval remains available.
4. During the audit, complete the legacy-reference audit in section 3.2.
   Authorized verifiers can still retrieve existing CoRs; unauthorized
   retrieval remains rejected.
5. After the audit is complete and durable storage is verified:
   - If switching to `supabase_s3`: Set `PRIVATE_COR_STORAGE_BACKEND=supabase_s3` only after all existing filesystem references have been accounted for and the migration decision is explicitly approved.
   - Set `PRIVATE_COR_UPLOADS_ENABLED=True` to re-enable new CoR submissions.
   - Verify a test submission succeeds through both paths.
   - Verify authorized CoR retrieval still works.

**Do not** change `PRIVATE_COR_STORAGE_BACKEND` before completing the legacy
CoR filesystem-reference audit. Do not synchronize a Blueprint that changes
the backend prematurely.

`PRIVATE_COR_UPLOADS_ENABLED` blocks only the two submission POST paths. It
does **not** block approval, rejection, CoR deletion, server deletion, cleanup
commands, or other database writes. A complete mutation cutoff is required
before backup/recovery procedures; see section 5.4.

**Rejected approaches (do not use):**

- Unsetting `PRIVATE_COR_STORAGE_BACKEND` or assigning an unsupported value: causes settings validation failure at startup, not a safe upload-only cutoff.
- Suspending the entire service: would make existing CoRs unavailable to
  authorized verifiers and is not a verified independent upload cutoff in
  this runbook.

---

## 4. Environment variables (names only)

Verify presence (not values) against `.env.example` and `render.yaml`:

**Required for production process**

- `DJANGO_DEBUG=False`
- `DJANGO_SECRET_KEY`
- `DJANGO_ALLOWED_HOSTS` (deployed hostname only)
- `CSRF_TRUSTED_ORIGINS` (`https://<hostname>`)
- `DJANGO_TRUST_PROXY_SSL_HEADER=True` (Render terminates TLS) **[Repo]**

**Database**

- `DATABASE_ENGINE=postgresql`
- `DATABASE_URL` (or discrete `POSTGRES_*`)
- `POSTGRES_SSLMODE=verify-full`
- `POSTGRES_SSLROOTCERT=/etc/secrets/supabase-postgres-ca.pem` on the Render service (Render Secret File path, mounted at runtime)
- For local migration commands from a trusted operator machine, obtain the Supabase PostgreSQL CA certificate from the Supabase project connection settings, store it securely outside the repository, and set `POSTGRES_SSLROOTCERT` to the actual local CA file path. Never commit the certificate to the repository.

**CoR storage**

- `PRIVATE_COR_STORAGE_BACKEND` — keep the existing Dashboard value until the section 3 audit is complete and a backend change is explicitly approved; `render.yaml` uses `sync: false` so Blueprint does not force `supabase_s3`
- `PRIVATE_COR_STORAGE_ROOT` when any filesystem backend or legacy FS refs remain
- `PRIVATE_COR_ALLOW_LEGACY_BARE_FS_REFS` only when Case B applies
- `SUPABASE_COR_BUCKET`, `SUPABASE_S3_ENDPOINT`, `SUPABASE_S3_REGION`
- `SUPABASE_S3_ACCESS_KEY_ID`, `SUPABASE_S3_SECRET_ACCESS_KEY`
- Bucket must remain **private**

**Email**

- `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend` (console rejected when `DEBUG=False`) **[Repo]**
- `EMAIL_HOST`, `EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD`, `DEFAULT_FROM_EMAIL`
- `EMAIL_PORT` — **do not assume 2525**. Free Render blocks 25/465/587 **[Docs]**. Set the port your existing provider actually supports for submission from restricted networks, or use an HTTPS API / paid instance. Leave the Dashboard value unchanged until verified.
- `EMAIL_USE_TLS=True` when using STARTTLS submission

Sender identity must be verified with the SMTP provider **[Unverified]** until a real message is received.

---

## 5. Database migrations (high priority)

### 5.1 Facts from the repository

- Announcement migrations `0005_announcement_worker_compatibility` and `0006_repair_announcement_compatibility` use `RunPython`, PostgreSQL trigger/function SQL **[Repo]**.
- **`0005` reverse** is conditional: it **refuses** to reverse while any null `submission_id` values exist (does not invent replacement IDs) **[Repo]** / staging runbook.
- **`0006` reverse** is a **no-op** (`RunPython.noop`) **[Repo]**.
- Both exist to keep older workers compatible with an expanded schema (nullable schedule fields, shadow `server_id`, triggers). Do not drop the compatibility `server_id` column or force `submission_id` non-null in this deployment **[Repo]** staging runbook.
- Django migrations are atomic by default unless `atomic = False` is set; still treat 0005/0006 as higher risk on databases with data.

### 5.2 Old workers and schema compatibility (reconciled with staging)

Render does **not** stop or drain old application workers when you migrate **[Docs]** / staging runbook.

Before rollout:

1. Compare the **currently deployed** release with the **pending** migration state.
2. Confirm whether the old worker can read/write against the **post-migration** schema (compatibility triggers and nullability are intentional for this path).
3. If old workers would fail against the new schema (or you are repairing a
   broken intermediate state), stop all database and storage mutations before
   applying the migration. The current repository cannot prove that a
   provider control exists or that it stops every write path. If no verified
   complete mutation cutoff is available, block the migration; do not invent
   a maintenance mode or assume that a service suspension is supported.
4. After migrate, verify **both**:
   - the **new** deploy commit, and
   - the intended **rollback** app release,
   can read/write announcements against the migrated schema before restoring traffic.
5. Rolling back the **application** does **not** undo 0005/0006. Prefer retaining the expanded schema. DB restore from backup is the real schema rollback path.

### 5.3 Scenarios

| Scenario | Procedure summary |
| --- | --- |
| Empty database (first migrate) | Backup recommended; serialized migration from a trusted machine |
| Existing database with data | Disable Auto Deploy → apply and verify a **complete mutation cutoff** → verified backup → `migrate --plan` → rehearse on a **separate** PostgreSQL DB → keep the complete cutoff active if old workers are incompatible → serialized migrate → deploy matching app → verify new + rollback release → restore traffic → re-enable Auto Deploy |
| Routine deploy, no pending migrations | Deploy only; record SHA |
| Failed migration | Stop; maintain the complete mutation cutoff; restore from backup only if the cutoff is verified from backup through restore; never drop production DB |
| Rollback after migrate succeeded | App rollback only if schema remains compatible; otherwise restore DB from backup or forward-fix; maintain the complete mutation cutoff during restore |

### 5.4 Controlled procedure (existing DB)

**Migration execution is serialized.** Exactly one designated operator executes production migrations. Multiple operators must not run migration commands concurrently. Before executing, check the migration state with `showmigrations`; if another operator reports that a migration has already completed, verify the current state with `showmigrations` before taking any action.

1. Disable Render Auto Deploy before publishing a migration-dependent commit to the deployment branch.
2. Apply a **complete mutation cutoff** before taking the rollback backup.
   `PRIVATE_COR_UPLOADS_ENABLED=False` is not sufficient: it blocks only
   `servers:server_request` and `servers:join_request` POST submissions.
   It does not block:
   - `servers:decide_server_request` or `servers:decide_join_request` POST
     decisions;
   - server deletion;
   - `cleanup_pending_cor_files` or any other CoR cleanup operation;
   - role changes, presidency transfer, or other database writes.

   The current repository has no tested mechanism that can safely stop all of
   these mutations while leaving reads and authorized CoR retrieval available.
   **Do not take the backup or proceed with migration until a real, tested,
   provider-supported or application-level complete mutation cutoff exists.**
   A maintenance-mode or service-suspension feature must not be invented or
   assumed from this runbook.
3. When a complete cutoff is implemented or verified, record exactly:
   - **Activation:** the actual environment/configuration or provider control
     used to stop every write path;
   - **Verification:** test every mutation path above and confirm it is denied,
     while read-only access and authorized CoR retrieval remain available;
   - **Maintenance:** keep the cutoff active from before backup through
     rehearsal, migration, deployment, and any restore/recovery;
   - **Lift:** remove the cutoff only after migration or recovery succeeds,
     database/storage consistency is verified, and the operator records the
     evidence.

   The current procedure cannot satisfy these requirements. If the cutoff
   mechanism is absent or cannot be verified, stop and document the blocker.
4. **Backup** Supabase (dashboard export or encrypted `pg_dump` offline). Record backup id/time (Asia/Manila).
5. From a trusted machine with production settings (never commit `.env`):
   `python manage.py showmigrations`
   `python manage.py migrate --plan`
6. **Rehearse** on a separate PostgreSQL database restored from that backup (**not SQLite**).
7. **After rehearsal, restore the production database connection settings** from the recorded production identity. Verify the production hostname and database name against the recorded production identity. Derive the Supabase project reference from the DATABASE_URL pooler username (the `postgres.<project-ref>` portion before `.pooler.supabase.com`) and compare it against the recorded Supabase project identity. Verify `sslmode=verify-full` and the intended production CA certificate path. Establish an actual database connection and verify the connected database identity before proceeding. Never print database passwords or the full connection URI.

   **Effective Django database identity and Supabase project reference
   verification (no secrets):** From a trusted machine with production
   `DATABASE_URL` configured, run:

   ```bash
   python manage.py shell <<'PY'
   import os
   from django.conf import settings
   from urllib.parse import urlparse

   database_url = os.environ.get("DATABASE_URL", "")
   parsed = urlparse(database_url)
   username = parsed.username or ""
   if username.startswith("postgres."):
       project_ref = username[len("postgres."):]
       print(f"Supabase project reference: {project_ref}")
   else:
       print("Supabase project reference: not derivable from pooler username")
   print(f"Database host: {parsed.hostname}")
   database = settings.DATABASES["default"]
   print(f"Effective Django database name: {database['NAME']}")
   options = database.get("OPTIONS", {})
   print(f"Configured SSL mode: {options.get('sslmode', 'not set')}")
   print(f"Configured CA path: {options.get('sslrootcert', 'not set')}")
   PY
   ```

   Compare the printed project reference, effective Django database name,
   hostname, SSL mode, and CA path with the recorded production identity.
   Confirm that the project reference and database name do **not** match the
   recorded staging identity. Any mismatch aborts the procedure.

   **Separate actual connected database identity check:** After the effective
   settings check succeeds, establish a real connection and print only the
   connected database name and SSL status:

   ```bash
   python manage.py shell <<'PY'
   from django.db import connection

   connection.ensure_connection()
   with connection.cursor() as cursor:
       cursor.execute(
           "SELECT current_database(), ssl "
           "FROM pg_stat_ssl "
           "WHERE pid = pg_backend_pid();"
       )
       database_name, ssl_status = cursor.fetchone()
   print(f"Connected database name: {database_name}")
   print(f"Connected SSL status: {ssl_status}")
   PY
   ```

   Compare the connected database name with the effective Django database
   name and the recorded production identity. A successful connection with
   `sslmode=verify-full` and the intended CA path is the CA-verification
   evidence; do not infer verification from a successful migration command.
8. Run `python manage.py showmigrations` and `python manage.py migrate --plan` only after the production connection verification in step 7 succeeds.
9. Apply the migration from the trusted operator machine:
   `python manage.py migrate --noinput`
   Run this only after the operator confirms the target is production. Never allow a successful rehearsal migration to be mistaken for a successful production migration. Never print database passwords or the full connection URI.
10. Confirm migration state: `python manage.py showmigrations`
11. Verify migration and application integrity (announcement read/write on migrated schema).
12. Deploy the application commit that matches the migrated schema.
13. Verify current release **and** intended rollback release against the DB (announcement read/write) before restoring traffic.
14. Restore traffic only after successful verification.
15. Lift the complete mutation cutoff only after all migration/recovery
    verification succeeds. Re-enable CoR uploads separately with
    `PRIVATE_COR_UPLOADS_ENABLED=True` and verify a test submission succeeds
    through both paths.
16. Re-enable Auto Deploy only when the deployment and migration sequencing is safe.
17. On failure: do not invent production fixes. Maintain the complete mutation
    cutoff and restore from backup only if the backup/recovery procedure has
    a verified cutoff from backup through restore completion.

Free Render has no Shell: all of the above runs from your machine (or controlled CI), not from a Render one-off **[Docs]**.

### 5.5 Announcement migration locking risk (0005 and 0006)

Announcement migrations `0005_announcement_worker_compatibility` and `0006_repair_announcement_compatibility` alter the `announcements_announcement` table:

- `0005` makes `event_date`, `event_time`, and `submission_id` nullable (`ALTER TABLE ... ALTER COLUMN`), adds the `server_id` column (`ALTER TABLE ... ADD COLUMN`), creates an index, and installs/removes triggers.
- `0006` repeats the repair for databases that already recorded an earlier version of `0005`.
- On SQLite, these operations rebuild the table and remove/reinstall triggers; on PostgreSQL, they use native column alterations and PL/pgSQL triggers.

Column alterations and trigger installation can hold locks that affect live announcement reads or writes. Worker compatibility alone does **not** mean a migration is safe to run against live traffic.

Whenever `0005` or `0006` alterations are executed against a live database:

- Apply and verify a complete mutation cutoff before the migration. The
  current repository has no mechanism that can prove every write path stopped;
  if the cutoff cannot be verified, block the migration.
- Keep the cutoff in place until the migration completes and the new schema is verified.
- Verify both the new deploy commit and the intended rollback release can read/write announcements against the migrated schema before restoring traffic.

Do not drop the compatibility `server_id` column or force `submission_id` non-null in this deployment. Rolling back the application does not undo 0005/0006; DB restore from backup is the real schema rollback path.

### 5.6 Failed migration recovery and database rollback

Before restoring any pre-deployment backup:

1. Apply and verify a complete mutation cutoff. The current repository cannot
   prove that a provider control stops every database and storage write.
   If the cutoff is absent or unverified, block recovery.
2. Confirm that application writes have stopped through the mutation-path
   verification described in section 5.4.
3. Restore the backup.
4. Verify database integrity and migration state (`showmigrations`).
5. Verify CoR storage references remain consistent. Restoring PostgreSQL does **not** automatically restore or reconcile separately stored CoR objects.
6. Reopen traffic only after verification.

Do not assume that restoring PostgreSQL automatically restores or reconciles separately stored CoR objects.

### 5.7 ContentReport expand-and-contract rollout

The moderation reporting migration is deliberately split:

1. Migration `0004_contentreport_description_and_more` adds nullable
   `description`, adds `is_archived` with a database default, and archives
   deterministic duplicate groups without deleting report data.
2. Migration `0005_contentreport_target_unique_constraints` reconciles any
   duplicates created during the expansion window, then installs the
   per-reporter/per-target uniqueness constraints.

Apply `0004` first. Its nullable description and database default for
`is_archived` allow older workers to omit those columns. The old application
may continue to submit reports during this phase, but it cannot be allowed to
write while `0005` is applied.

Before `0005`, stop or drain every worker that can submit content reports and
verify a complete mutation cutoff. Render does not stop or drain old workers,
and this repository does not provide a verified provider control that stops
all database writes. If that cutoff cannot be proven, block `0005`; do not
assume that application-level duplicate handling protects workers still
running the old code.

The project has no automated mechanism that can verify whether an old
report-writing worker remains active. Disabling Render Auto Deploy is not a
worker cutoff, and the repository does not support a maintenance mode or a
provider-supported mutation cutoff. Do not add an environment variable or
worker-count check as a substitute; neither can prove that every write path
has stopped.

Mandatory operator sequence:

1. Apply migration `0004` first and verify that the nullable `description`
   column and `is_archived` database default are present.
2. Keep old workers running only during the 0004 compatibility window.
3. Immediately before applying 0005, stop or drain every old worker that can
   submit content reports, and verify through an external provider control or
   a manually verified service suspension that no report-writing database
   connection remains.
4. If that verification is unavailable, block 0005. Do not apply it merely
   because the runbook instructs an operator to drain workers.
5. Apply 0005 while the verified cutoff remains active.
6. Deploy the matching application release, verify report submission and
   duplicate rejection, then restore traffic.

Migration 0005 must not run before the old-worker drain because its unique
constraints reject inserts from workers that do not understand the new
archive-aware uniqueness rules. Application-level handling in the new release
cannot protect workers that are still running old code.

After `0005` succeeds, deploy the matching application release and verify
report submission, duplicate rejection, and the archived-report behavior.
For rollback, reverse `0005` before rolling back to an application release
that does not know the target uniqueness constraints. Reversing `0004`
restores every archived report to active state and removes the expanded
columns; it is not a substitute for removing `0005` constraints.

Reversing 0004 necessarily removes the `description` column. Any
user-provided report description stored in that column is therefore lost
after rollback. Duplicate rows remain, decision outcomes/reasons/actors/times
remain, and the `is_archived` marker is removed. A rollback that must retain
descriptions requires a verified database backup or a separate forward-fix
that preserves descriptions before 0004 is reversed; the reverse migration
cannot reconstruct descriptions that no longer exist.

### SQLite concurrency limitation

The repository's deterministic SQLite lock-recovery tests inject
`OperationalError` at the service boundary and verify that only a confirmed
existing report is returned. A real concurrent SQLite insert integration test
was investigated with two Django connections and a barrier after the initial
target lookup. The shared-memory test database produced a persistent
read-to-write lock cycle; the bounded recovery window exhausted without a
confirmed report. The test database therefore cannot reliably reproduce a
real concurrent insert race without becoming flaky. Do not claim the synthetic
lock-recovery tests prove an actual SQLite concurrent insert.

---

## 6. Application deploy (existing service)

1. Complete section 0 audit and section 3 CoR audit.
2. For migration-dependent commits, follow the Auto Deploy sequencing in section 5.4: disable Render Auto Deploy before publishing the migration-dependent commit to the deployment branch, and re-enable Auto Deploy only when the deployment and migration sequencing is safe. Merely recording the Auto Deploy setting is not sufficient.
3. Align dashboard **Start Command** when you intentionally change it:
   `gunicorn --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 150 config.wsgi:application`
   Rationale: Free tier ~512 MB RAM; single worker; threads for modest concurrency; 150s timeout matches prior project setting **[Repo]**.
4. Build command:
   `pip install -r requirements.txt && python manage.py collectstatic --noinput`
5. Deploy the target commit; record **deployed SHA** and timestamp (Asia/Manila).
6. Confirm process comes up in Render logs (no secret values).

---

## 7. Email on Free Render

- Ports **25, 465, 587** are blocked on Free web services **[Docs]**.
- Least-disruptive options:
  1. Keep the existing SMTP provider; set `EMAIL_PORT` only to a port that provider documents and that is reachable from Free Render; verify with a real send.
  2. Use the provider's **HTTPS API** (code/dependency change requires separate approval).
  3. Upgrade the Render instance to paid if you must use 587/465.
- **Do not hardcode 2525** in the Blueprint as a guaranteed working value. The repository `render.yaml` leaves `EMAIL_PORT` as a Dashboard env (`sync: false`) so the existing provider configuration is preserved until verified.
- A successful Django configuration check is **not** proof of delivery. Require inbox receipt in the smoke record.

---

## 8. Static files, HTTPS, security **[Repo]**

Production settings (`DJANGO_DEBUG=False`) enable WhiteNoise + manifest static storage, `SECURE_SSL_REDIRECT`, HSTS, secure cookies, and proxy SSL header only when `DJANGO_TRUST_PROXY_SSL_HEADER=True`.

Verify on the **actual** hostname (not the `.env.example` placeholder).

---

## 9. CoR private storage (runtime) **[Repo]**

- Backend remains the existing production value until section 3 audit and explicit approval; then `supabase_s3` if chosen.
- Bucket private; no public object URLs.
- Smoke with **synthetic** PDFs only (≤ 6 MB), using the actual configured
  backend and verifying its durability and privacy properties.
- After approval/rejection, object must be deleted per product rules.
- Unauthenticated / unauthorized fetch must fail.

---

## 10. Backups

- Free Supabase does not replace a tested backup process.
- Optional workflow: `docs/optional/db-backup.workflow.yml` (inert until copied to `.github/workflows/` in a private repo with secrets).
- Presence of that file is **not** a running schedule.
- **Archive inventory** (`pg_restore --list`) is a preliminary check only.
- **Restore verification** requires loading the dump into a **separate disposable PostgreSQL database** and confirming the app or SQL can read expected tables. Mark restore **NOT TESTED** until that succeeds.
- Manual backup before risky migrations remains mandatory.

---

## 11. Local checks before a production deploy

```bash
python manage.py check --settings=config.settings_test
python manage.py makemigrations --check --dry-run --settings=config.settings_test
python manage.py test --settings=config.settings_test   # or the agreed focused suite
```

The default `config.settings` module registers a loopback-only test runner and rejects remote test-database creation; automated tests require `--settings=config.settings_test`. Local PASS does not equal production PASS.

---

## 12. After deploy

Complete `docs/production-smoke-test-record.md` with real URLs, SHAs, and evidence.

**Acceptance gate:** No check may be marked PASS without recorded evidence in the Evidence / reference column. A check left blank or marked NOT TESTED blocks "Issue #50 complete" unless explicitly approved, justified, and recorded with the approving person and date. Email delivery (row 12) requires actual inbox receipt; backup restoration (row 22) requires a successful restore into a separate disposable PostgreSQL database; CoR durability and authorization checks require recorded verification against the live service.

Any FAIL or BLOCKED item—including unresolved legacy CoR filesystem references—blocks "Issue #50 complete" claims.
