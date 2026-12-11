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

### 3.4 CoR upload cutoff during the audit-to-cutover window

CodeRabbit Finding 2 requires a way to stop new CoR submissions during the legacy audit-to-cutover window while preserving authorized CoR retrieval. The application now supports a configurable upload cutoff through the `PRIVATE_COR_UPLOADS_ENABLED` setting.

**Configuration setting:**

- `PRIVATE_COR_UPLOADS_ENABLED` — Boolean, defaults to `True`. When set to `False`, new CoR submissions through both `servers:server_request` (POST) and `servers:join_request` (POST) are rejected with a 503 response. CoR retrieval views (`servers:join_request_cor` GET, `servers:server_request_cor` GET) continue to work for authorized verifiers. No model changes or migrations are required.

**Operator procedure for the audit-to-cutover window:**

1. **Before the audit begins:** Set `PRIVATE_COR_UPLOADS_ENABLED=False` in the production environment (Render Dashboard env var or local `.env` for trusted-machine commands). This blocks all new CoR submissions immediately.

2. **Verify the cutoff:** Attempt a test submission through both the server-request and join-request forms. Both must return 503 with the "CoR uploads are temporarily disabled" message. Confirm no new CoR objects are created in storage.

3. **During the audit:** Complete the legacy-reference audit in section 3.2. Authorized verifiers (active President, platform Admin) can still retrieve existing CoRs through the retrieval views. Unauthorized retrieval remains rejected.

4. **After the audit is complete and durable storage is verified:**
   - If switching to `supabase_s3`: Set `PRIVATE_COR_STORAGE_BACKEND=supabase_s3` only after all existing filesystem references have been accounted for and the migration decision is explicitly approved.
   - Set `PRIVATE_COR_UPLOADS_ENABLED=True` to re-enable new CoR submissions.
   - Verify a test submission succeeds through both paths.
   - Verify authorized CoR retrieval still works.

5. **Do not** change `PRIVATE_COR_STORAGE_BACKEND` before completing the legacy CoR filesystem-reference audit. Do not synchronize a Blueprint that changes the backend prematurely.

**Rejected approaches (do not use):**

- Unsetting `PRIVATE_COR_STORAGE_BACKEND` or assigning an unsupported value: causes settings validation failure at startup, not a safe upload-only cutoff.
- Suspending the entire service: would make existing CoRs unavailable to authorized verifiers.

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
3. If old workers would fail against the new schema (or you are repairing a broken intermediate state), **stop/drain traffic** using the hosting provider's controls (suspend / manual deploy pause / temporary maintenance) **before** applying the migration. Migration notes or a successful command are not proof that workers stopped.
4. After migrate, verify **both**:
   - the **new** deploy commit, and
   - the intended **rollback** app release,
   can read/write announcements against the migrated schema before restoring traffic.
5. Rolling back the **application** does **not** undo 0005/0006. Prefer retaining the expanded schema. DB restore from backup is the real schema rollback path.

### 5.3 Scenarios

| Scenario | Procedure summary |
| --- | --- |
| Empty database (first migrate) | Backup recommended; serialized migration from a trusted machine |
| Existing database with data | Disable Auto Deploy → apply write cutoff → verified backup → `migrate --plan` → rehearse on a **separate** PostgreSQL DB → stop/drain if incompatible → serialized migrate → deploy matching app → verify new + rollback release → restore traffic → re-enable Auto Deploy |
| Routine deploy, no pending migrations | Deploy only; record SHA |
| Failed migration | Stop; maintain write cutoff; restore from backup if schema partially applied and not recoverable; never drop production DB |
| Rollback after migrate succeeded | App rollback only if schema remains compatible; otherwise restore DB from backup or forward-fix; maintain write cutoff during restore |

### 5.4 Controlled procedure (existing DB)

**Migration execution is serialized.** Exactly one designated operator executes production migrations. Multiple operators must not run migration commands concurrently. Before executing, check the migration state with `showmigrations`; if another operator reports that a migration has already completed, verify the current state with `showmigrations` before taking any action.

1. Disable Render Auto Deploy before publishing a migration-dependent commit to the deployment branch.
2. Apply the production write cutoff: set `PRIVATE_COR_UPLOADS_ENABLED=False`. This blocks new CoR submissions through both `servers:server_request` (POST) and `servers:join_request` (POST) while keeping public reads and authorized CoR retrieval available. Do not suspend the Render service if doing so would prevent deployment.
3. Confirm that CoR uploads have been disabled (attempt a test submission through both paths; both must return 503). Maintain the write cutoff until migration succeeds or any necessary restore has completed.
4. **Backup** Supabase (dashboard export or encrypted `pg_dump` offline). Record backup id/time (Asia/Manila).
5. From a trusted machine with production settings (never commit `.env`):
   `python manage.py showmigrations`
   `python manage.py migrate --plan`
6. **Rehearse** on a separate PostgreSQL database restored from that backup (**not SQLite**).
7. **After rehearsal, restore the production database connection settings** from the recorded production identity. Verify the production hostname and database name against the recorded production identity. Derive the Supabase project reference from the DATABASE_URL pooler username (the `postgres.<project-ref>` portion before `.pooler.supabase.com`) and compare it against the recorded Supabase project identity. Verify `sslmode=verify-full` and the intended production CA certificate path. Establish an actual database connection and verify the connected database identity before proceeding. Never print database passwords or the full connection URI.

   **Supabase project reference verification (no secrets):** From a trusted machine with `DATABASE_URL` configured, run:

   ```bash
   python manage.py shell <<'PY'
   import os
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
   print(f"Database name: {parsed.path.lstrip('/') if parsed.path else 'not set'}")
   PY
   ```

   Compare the printed project reference with the recorded Supabase project identity before proceeding.
8. Run `python manage.py showmigrations` and `python manage.py migrate --plan` only after the production connection verification in step 7 succeeds.
9. Apply the migration from the trusted operator machine:
   `python manage.py migrate --noinput`
   Run this only after the operator confirms the target is production. Never allow a successful rehearsal migration to be mistaken for a successful production migration. Never print database passwords or the full connection URI.
10. Confirm migration state: `python manage.py showmigrations`
11. Verify migration and application integrity (announcement read/write on migrated schema).
12. Deploy the application commit that matches the migrated schema.
13. Verify current release **and** intended rollback release against the DB (announcement read/write) before restoring traffic.
14. Restore traffic only after successful verification.
15. Re-enable CoR uploads: set `PRIVATE_COR_UPLOADS_ENABLED=True`. Verify a test submission succeeds through both paths.
16. Re-enable Auto Deploy only when the deployment and migration sequencing is safe.
17. On failure: do not invent production fixes; restore from backup if required.

Free Render has no Shell: all of the above runs from your machine (or controlled CI), not from a Render one-off **[Docs]**.

### 5.5 Announcement migration locking risk (0005 and 0006)

Announcement migrations `0005_announcement_worker_compatibility` and `0006_repair_announcement_compatibility` alter the `announcements_announcement` table:

- `0005` makes `event_date`, `event_time`, and `submission_id` nullable (`ALTER TABLE ... ALTER COLUMN`), adds the `server_id` column (`ALTER TABLE ... ADD COLUMN`), creates an index, and installs/removes triggers.
- `0006` repeats the repair for databases that already recorded an earlier version of `0005`.
- On SQLite, these operations rebuild the table and remove/reinstall triggers; on PostgreSQL, they use native column alterations and PL/pgSQL triggers.

Column alterations and trigger installation can hold locks that affect live announcement reads or writes. Worker compatibility alone does **not** mean a migration is safe to run against live traffic.

Whenever `0005` or `0006` alterations are executed against a live database:

- Apply the production write cutoff before the migration (suspend/drain traffic, confirm writes have stopped).
- Keep the cutoff in place until the migration completes and the new schema is verified.
- Verify both the new deploy commit and the intended rollback release can read/write announcements against the migrated schema before restoring traffic.

Do not drop the compatibility `server_id` column or force `submission_id` non-null in this deployment. Rolling back the application does not undo 0005/0006; DB restore from backup is the real schema rollback path.

### 5.6 Failed migration recovery and database rollback

Before restoring any pre-deployment backup:

1. Suspend or drain application traffic using Render's hosting controls.
2. Confirm that application writes have stopped.
3. Restore the backup.
4. Verify database integrity and migration state (`showmigrations`).
5. Verify CoR storage references remain consistent. Restoring PostgreSQL does **not** automatically restore or reconcile separately stored CoR objects.
6. Reopen traffic only after verification.

Do not assume that restoring PostgreSQL automatically restores or reconciles separately stored CoR objects.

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
- Smoke with **synthetic** PDFs only (≤ 6 MB).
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
