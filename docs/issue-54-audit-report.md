# Issue #54 — Production CoR Storage Security and Deletion Compliance Audit Report

**Repository:** `kennethvelasco-dev/curator-class-forum`  
**Branch:** `feature/issue-54-cor-storage-security-audit`  
**Commit:** `1239fc6`  
**Environment:** Production (Render web service + Supabase PostgreSQL + Supabase S3)

## 1. Audit Scope and Environment

This audit verifies Issue #54 acceptance criteria against the production environment:

- **FR-007:** CoR files must be visible only to the verifier.
- **FR-009:** On approval, record membership, grant channel access, delete stored CoR file.
- **Section 11:** Security, privacy, and data retention.
- **Acceptance criterion 1:** Zero orphaned or undeleted CoR files on production server.
- **Acceptance criterion 2:** Direct file URL access without an active verification session returns HTTP 403 or 404.

**Production resources verified (reusing existing infrastructure only):**
- Existing Render web service `curator-class-forum` connected to existing Supabase project.
- Existing Supabase PostgreSQL (DATABASE_URL, sslmode=verify-full).
- Existing private Supabase S3-compatible bucket `curator-cor`.
- No new service, database, bucket, or infrastructure was created.

## 2. Production Database Reference Inventory

**Method:** Read-only SQL inventory against `servers_serverrequest` and `servers_joinrequest`, parsed via `DATABASE_URL` (same behavior as Django's `dj_database_url` in `config/settings.py`). All queries use the read-only transaction option `default_transaction_read_only=on`.

**Table names and columns verified against Django migrations** (`0001_initial.py`, `0002_cor_cleanup_lifecycle.py`) and `apps/servers/models.py`. All fields match: `cor_file`, `status`, `cor_cleanup_status`, `cor_cleanup_attempts`, `cor_cleanup_last_attempt_at`, `reviewed_by_id`, `reviewed_at`.

**Results:**

| Table | total_rows | non_empty_refs | fs_refs | s3_refs | bare_refs |
|---|---|---|---|---|---|
| `servers_serverrequest` | 0 | 0 | 0 | 0 | 0 |
| `servers_joinrequest` | 0 | 0 | 0 | 0 | 0 |

**Scope note:** These findings establish only a point-in-time inventory of the queried database and bucket at the time of the audit. They do not demonstrate that the approval/rejection deletion lifecycle works, since no requests or decisions existed to exercise it.

**Status × cleanup groups:** No rows exist, so no status/cleanup combinations were found.

**Decided requests holding CoR references:** 0 (none — no requests exist).
**Legacy bare references:** 0 (none — no requests exist).
**Cleanup pending/processing:** 0 (none — no requests exist).

**Connected database:** `postgres` (Supabase default database name).

## 3. Actual Private Storage Inventory

**Method:** Read-only paginated `list_objects_v2` against Supabase S3 bucket `curator-cor` using the project's existing Supabase S3 credentials and endpoint. Object keys and ETags were not downloaded, printed, or persisted.

**Results:**

| Bucket | Objects found |
|---|---|
| `curator-cor` | 0 |

No objects exist in the bucket.

**Filesystem inventory:** The audit did not inventory legacy filesystem storage under `PRIVATE_COR_STORAGE_ROOT`. Per `config/storage_settings.py`, when `PRIVATE_COR_STORAGE_BACKEND=filesystem`, the filesystem root is resolved from `PRIVATE_COR_STORAGE_ROOT` (or, in debug mode, from `BASE_DIR.parent / "private_cor_storage"`). The production Render filesystem may or may not be persistent, and no production filesystem inventory was performed. Zero filesystem orphans are NOT claimed.

## 4. Database-to-Storage Reconciliation

**Method:** All database CoR references were parsed (`fs:`, `s3:`, bare, malformed) and compared against storage object keys. Reconciliation is exact because both sides are empty.

| Category | Count | Details |
|---|---|---|
| Database CoR references (all tables) | 0 | — |
| Storage objects (bucket) | 0 | — |
| Matched references/objects | 0 | — |

## 5. Classification of Files

| Classification | Count | Status |
|---|---|---|
| Valid pending-request objects | 0 | N/A — no pending requests exist |
| Objects after decision (still in storage) | 0 | N/A — no decided requests exist |
| Orphaned Supabase bucket objects (no DB ref) | 0 | None observed in bucket |
| Missing referenced Supabase objects (DB ref, no storage object) | 0 | None observed |
| Failed or pending cleanup operations | 0 | None observed |
| Legacy bare references | 0 | None observed |

**Scope limitation:** Zero counts above apply only to the queried Supabase database and Supabase bucket. No filesystem inventory was performed, so zero filesystem orphans are not claimed. The absence of rows and objects means the deletion lifecycle (approve/reject → delete CoR per FR-009) was not exercised and cannot be verified from this inventory.

## 6. Access-Control Verification

### 6.1 Supabase Bucket Configuration (Manually Verified)

The following were confirmed via Supabase dashboard inspection:

| Setting | Verified Value | Source |
|---|---|---|
| Public bucket | OFF | Supabase dashboard screenshot |
| File-size restriction | ON, 6 MB | Supabase dashboard screenshot |
| MIME restriction | ON, `application/pdf` | Supabase dashboard screenshot |

### 6.2 Unauthenticated Bucket Listing

**Test:** `list_objects_v2(Bucket=curator-cor, MaxKeys=1)` with no credentials.

**Result:** HTTP **403** with `InvalidAccessKeyId`.

**Interpretation:** Unauthenticated bucket listing is denied. Bucket is private at the S3-compatible endpoint level.

### 6.3 Unauthenticated Direct Object Access

**Status: UNTESTED.**

**Reason:** The bucket contains zero objects, so there is no existing object key to probe. The audit script's direct-object probe reported `BLOCKED` (no existing object to probe).

**Not claimed:** Direct object authorization is NOT verified as passing. This remains an outstanding check for when objects exist.

### 6.4 Django Endpoint Authorization

Verified via local automated test suite (`apps/servers/test_cor_authorization.py`, `test_server_request_views.py`, combined CoR suite, full suite). Both `servers:server_request_cor` and `servers:join_request_cor` return HTTP 403/404 for anonymous/unauthorized users and HTTP 200 for authorized verifiers with `Cache-Control: private, no-store` and no storage references exposed.

**Scope note:** Local test results validate code behavior but are not production evidence.

## 7. Evidence Supporting Each Finding

| Finding | Evidence | Redaction applied |
|---|---|---|
| DB connection succeeded | Connected to `postgres` via `DATABASE_URL` | Password, host, user redacted |
| `servers_serverrequest.total_rows = 0` | Read-only SQL `COUNT(*)` | No sensitive data |
| `servers_joinrequest.total_rows = 0` | Read-only SQL `COUNT(*)` | No sensitive data |
| Bucket `curator-cor` objects = 0 | `list_objects_v2` paginated read | Object keys/ETags redacted |
| Orphaned objects = 0 | Reconciliation of empty DB vs empty bucket | No sensitive data |
| Public bucket = OFF | Supabase dashboard screenshot | Bucket name referenced only |
| File-size restriction = ON, 6 MB | Supabase dashboard screenshot | No sensitive data |
| MIME restriction = ON, `application/pdf` | Supabase dashboard screenshot | No sensitive data |
| Unauthenticated bucket list = 403 `InvalidAccessKeyId` | S3 API response | No sensitive data |
| Unauthenticated direct object access = UNTESTED | No objects exist to probe | N/A |

**Redaction:** No credentials, object keys, ETags, user IDs, or student information were printed, logged, or persisted. Output was written to a redacted file outside the repository (`C:\Users\Kenneth\AppData\Local\Temp\kilo\issue54_audit_output.txt`).

## 8. Unresolved Risks and Blockers

1. **Unverified direct object access (acceptance criterion 2 partially unverified):** Cannot test unauthenticated `HEAD`/`GET` against an existing object because the bucket is empty. This check must be repeated when a CoR object exists in production.

2. **Database identity vs production Django:** The audit connected to database `postgres` via `DATABASE_URL`. Per `config/settings.py:261-341`, Django prioritizes `DATABASE_URL` when set and falls back to individual `POSTGRES_*` variables otherwise. The audited connection used `DATABASE_URL`, which matches Django's configured production path. However, independent confirmation that the audited `DATABASE_URL` resolves to the same database used by the deployed Django application could not be independently established from repository inspection alone. Database identity remains a limitation.

3. **Deletion lifecycle not demonstrated:** With zero requests and zero objects, the approve/reject → delete CoR lifecycle (FR-009) has not been exercised in production. This is an inherent consequence of an empty production database, not a defect.

4. **Supabase REST API vs S3 endpoint:** The application uses the S3-compatible endpoint via `django-storages`/`boto3`. Supabase buckets have an independent public/private flag governing the REST API path (`/storage/v1/object/...`). The S3-level privacy was verified; REST API-level privacy requires a separate Supabase dashboard check.

## 9. Acceptance-Criteria Status

| # | Criterion | Status | Basis |
|---|---|---|---|
| 1 | Zero orphaned or undeleted CoR files on production server | **PARTIAL / UNVERIFIED** | Point-in-time inventory: DB has 0 references; Supabase bucket has 0 objects. Reconciliation found 0 orphans, 0 missing references, 0 pending cleanup. However, no filesystem inventory was performed (zero filesystem orphans not claimed), the deletion lifecycle was not exercised (no requests/decisions exist), and database identity with deployed Django could not be independently established. Zero observed counts do not prove zero production orphans. |
| 2 | Direct file URL access returns HTTP 403/404 | **PARTIAL / UNTESTED** | Unauthenticated bucket listing: HTTP 403 `InvalidAccessKeyId` ✓. Unauthenticated direct object access: UNTESTED (no objects exist to probe). Cannot claim full PASS until an object exists and direct access is probed. |

## 10. Final Recommendation

**Issue #54 is PARTIALLY VERIFIED, not fully signed off.**

**Verified:** Production Supabase database queried via `DATABASE_URL` contains zero CoR references in `servers_serverrequest` and `servers_joinrequest`; Supabase bucket `curator-cor` contains zero objects; bucket is private (403 on unauthenticated listing); size (6 MB) and MIME (`application/pdf`) restrictions are enforced at the bucket level; reconciliation found 0 orphaned bucket objects, 0 missing referenced objects, and 0 pending cleanup operations.

**Not verified:** Criterion 1 is PARTIAL because no filesystem inventory was performed (zero filesystem orphans not claimed), the deletion lifecycle (approve/reject → delete CoR per FR-009) was not exercised because no requests or decisions exist, and database identity with deployed Django could not be independently established. Criterion 2 is PARTIAL because unauthenticated direct object access against an existing object could not be tested (bucket is empty). These are inherent to an empty production environment, not defects.

**Recommended next step:** When production CoR objects exist (after go-live), repeat the unauthenticated direct object probe against an existing object key to complete acceptance criterion 2, and perform a filesystem inventory under `PRIVATE_COR_STORAGE_ROOT` if filesystem storage is configured in production. Until then, criterion 1 remains PARTIAL/UNVERIFIED and criterion 2 remains PARTIAL/UNTESTED.

---

## Files Changed

| File | Change |
|------|--------|
| `docs/issue-54-audit-report.md` | Created — Issue #54 production audit report with collected evidence, acceptance-criteria status, and unresolved risks |
| `docs/production-smoke-test-record.md` | Updated rows 14–16, 23–24 with verified CoR privacy/storage evidence where applicable |

---

## Production-Smoke-Test-Record Updates

The following rows in `docs/production-smoke-test-record.md` were updated with verified production evidence:

| Row | Check | Evidence | Status |
|---|---|---|---|
| 14 | Server create/join (if in scope) | Production DB: 0 server/join requests; bucket: 0 objects | NOT TESTED (no submissions exist) |
| 15 | CoR privacy | Bucket public=OFF; unauthenticated list=403; direct object untested (no objects) | PARTIAL |
| 16 | CoR deletion | 0 objects to delete; lifecycle not demonstrated | NOT TESTED |
| 23 | CoR upload cutoff and retrieval | Not verified in production (no submissions) | NOT TESTED |
| 24 | Durable private storage | 0 objects; bucket private; size/MIME restrictions enforced | PARTIAL |

No application code, migrations, production configuration, or storage was modified.
