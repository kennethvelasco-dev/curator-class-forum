# Production Smoke Test Record (Issue #50)

**Evidence template only.** Leave results blank until executed.
Never mark PASS without recorded evidence.
Local automated tests are not substitutes for live production checks.

## Deployment identity

| Field | Value |
| --- | --- |
| Render service name | curator-class-forum |
| Actual deployed URL | |
| Actual deployed commit SHA | |
| Deployment timestamp (Asia/Manila) | |
| Render service status (Dashboard) | |
| Plan (Free / paid) | |
| Region | |
| Branch deployed | |
| Operator | |
| Baseline expected | `0b459e92d3b78002242e2b343c6200bc43f338c5` (or later approved SHA) |

## Status legend

`PASS` / `FAIL` / `BLOCKED` / `NOT TESTED` / `PARTIAL`

## Checks

| # | Check | Expected | Actual | Evidence / reference | Status |
| --- | --- | --- | --- | --- | --- |
| 1 | Service reachable | HTTPS 200 on deployed URL | | | |
| 2 | HTTP→HTTPS redirect | Redirect to HTTPS | | | |
| 3 | TLS certificate | Valid for hostname | | | |
| 4 | HSTS | `Strict-Transport-Security` present | | | |
| 5 | Secure cookies | Session/CSRF `Secure` when logged in | | | |
| 6 | Static assets | CSS/JS 200, correct content-type | | | |
| 7 | `DEBUG` off | No debug error pages / toolbar | | | |
| 8 | Database connectivity | App serves DB-backed pages; no SSL errors in logs | | | |
| 9 | Migration integrity | `showmigrations` all applied; application and intended rollback release remain compatible | | | |
| 10 | Legacy CoR audit | Filesystem/`fs:`/bare refs accounted for; Free ephemeral disk risk documented | | | |
| 11 | Registration | Synthetic institutional email can register | | | |
| 12 | Email verification | Verification message **received** (inbox or spam noted) | | | |
| 13 | Login / logout | Success path; wrong password fails clearly | | | |
| 14 | Server create/join (if in scope) | Synthetic CoR PDF only; normal enabled submission succeeds through the actual configured durable backend | | Production DB: 0 server_requests and 0 join_requests; Supabase bucket `curator-cor`: 0 objects. No submissions exist to test. | NOT TESTED |
| 15 | CoR privacy | Unauthorized user cannot read another object | | Supabase bucket public=OFF; unauthenticated bucket listing returned HTTP 403 `InvalidAccessKeyId`. Direct object access UNTESTED (no objects exist to probe). | PARTIAL |
| 16 | CoR deletion | Object removed after approve/reject | | 0 objects in bucket; 0 requests in DB. Deletion lifecycle not demonstrated (no records exist). | NOT TESTED |
| 17 | Announcements / notifications (if deployed) | Create dated announcement; notification visible | | | |
| 18 | Error logs | No repeated 500s on smoke paths | | | |
| 19 | Cold start (Free) | Time to first response after idle recorded | | | |
| 20 | Backup dump | Encrypted dump completed (manual or workflow) | | | |
| 21 | Backup archive inventory | `pg_restore --list` succeeds (preliminary only) | | | |
| 22 | Backup restore verification | Dump restored into a **separate disposable** PostgreSQL database; tables readable | | | |
| 23 | CoR upload cutoff and retrieval | Both submission POST paths return HTTP 503 with no database record or storage object; authorized retrieval remains available and unauthorized retrieval remains denied | | Not verified in production (no submissions exist; code-level tests pass locally but are not production evidence). | NOT TESTED |
| 24 | Durable private storage | Actual configured backend (private Supabase or approved durable filesystem) is durable and private; existing legacy references remain accessible | | Bucket private (403 on unauthenticated list); file-size restriction ON (6 MB); MIME restriction ON (`application/pdf`). No objects to test durability against. | PARTIAL |
| 25 | Database identity and TLS verification | Effective Django database name, actual connected database, Supabase project reference, production/staging separation, `verify-full`, and intended CA evidence all match recorded identities | | | |

Row 22 remains **NOT TESTED** until an actual restore into a disposable database succeeds. Row 21 alone does not satisfy restore verification.

**Acceptance gate:** No check may be marked PASS without recorded evidence in the Evidence / reference column. `PARTIAL`, `NOT TESTED`, `BLOCKED`, and blank checks must prevent declaring Issue #50 complete unless explicitly approved, justified, and recorded with the approving person and date. Email delivery (row 12) requires actual inbox receipt; backup restoration (row 22) requires a successful restore into a separate disposable PostgreSQL database; CoR cutoff/retrieval (row 23), durable private storage (row 24), database identity/TLS (row 25), and migration integrity (row 9) require recorded live evidence.

## Local automated tests (not production)

| Command | Result | Notes |
| --- | --- | --- |
| `python manage.py check --settings=config.settings_test` | | |
| `python manage.py makemigrations --check --dry-run --settings=config.settings_test` | | |
| Focused / full test suite with `--settings=config.settings_test` | | |

## Deviations and Free-tier limitations observed

|

## Sign-off

| Role | Name | Date (Asia/Manila) | Decision |
| --- | --- | --- | --- |
| Developer 1 | | | accept / reject |
| Developer 2 | | | accept / reject |
