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

Synthetic test PDFs only. Never real student CoRs.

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
- `POSTGRES_SSLROOTCERT=/etc/secrets/supabase-postgres-ca.pem`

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
| Empty database (first migrate) | Backup recommended; `migrate` from a trusted machine |
| Existing database with data | Verified backup → `migrate --plan` → rehearse on a **separate** PostgreSQL DB → stop/drain if incompatible → migrate → deploy matching app → verify new + rollback release → restore traffic |
| Routine deploy, no pending migrations | Deploy only; record SHA |
| Failed migration | Stop; restore from backup if schema partially applied and not recoverable; never drop production DB |
| Rollback after migrate succeeded | App rollback only if schema remains compatible; otherwise restore DB from backup or forward-fix |

### 5.4 Controlled procedure (existing DB)

1. **Backup** Supabase (dashboard export or encrypted `pg_dump` offline). Record backup id/time (Asia/Manila).
2. From a trusted machine with production settings (never commit `.env`):
   `python manage.py showmigrations`
   `python manage.py migrate --plan`
3. **Rehearse** on a separate PostgreSQL database restored from that backup (**not SQLite**).
4. If workers are incompatible with the target schema: **stop/drain** the Render service (or otherwise take traffic offline) before migrate.
5. Apply: `python manage.py migrate --noinput`
6. Confirm: `python manage.py showmigrations`
7. Deploy the application commit that matches the migrated schema.
8. Verify current release **and** intended rollback release against the DB (announcement read/write).
9. Restore traffic.
10. On failure: do not invent production fixes; restore from backup if required.

Free Render has no Shell: all of the above runs from your machine (or controlled CI), not from a Render one-off **[Docs]**.

---

## 6. Application deploy (existing service)

1. Complete section 0 audit and section 3 CoR audit.
2. Ensure branch = `dev` (or the agreed production branch) and Auto Deploy policy is understood.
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
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test   # or the agreed focused suite
```

Local PASS does not equal production PASS.

---

## 12. After deploy

Complete `docs/production-smoke-test-record.md` with real URLs, SHAs, and evidence.
Any FAIL or BLOCKED item—including unresolved legacy CoR filesystem references—blocks "Issue #50 complete" claims.
