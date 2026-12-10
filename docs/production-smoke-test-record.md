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

`PASS` / `FAIL` / `BLOCKED` / `NOT TESTED`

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
| 9 | Migrations applied | `showmigrations` all applied for deployed SHA | | | |
| 10 | Legacy CoR audit | Filesystem/`fs:`/bare refs accounted for; Free ephemeral disk risk documented | | | |
| 11 | Registration | Synthetic institutional email can register | | | |
| 12 | Email verification | Verification message **received** (inbox or spam noted) | | | |
| 13 | Login / logout | Success path; wrong password fails clearly | | | |
| 14 | Server create/join (if in scope) | Synthetic CoR PDF only | | | |
| 15 | CoR privacy | Unauthorized user cannot read another object | | | |
| 16 | CoR deletion | Object removed after approve/reject | | | |
| 17 | Announcements / notifications (if deployed) | Create dated announcement; notification visible | | | |
| 18 | Error logs | No repeated 500s on smoke paths | | | |
| 19 | Cold start (Free) | Time to first response after idle recorded | | | |
| 20 | Backup dump | Encrypted dump completed (manual or workflow) | | | |
| 21 | Backup archive inventory | `pg_restore --list` succeeds (preliminary only) | | | |
| 22 | Backup restore verification | Dump restored into a **separate disposable** PostgreSQL database; tables readable | | | |

Row 22 remains **NOT TESTED** until an actual restore into a disposable database succeeds. Row 21 alone does not satisfy restore verification.

**Acceptance gate:** No check may be marked PASS without recorded evidence in the Evidence / reference column. A check left blank or marked NOT TESTED blocks "Issue #50 complete" unless explicitly approved, justified, and recorded with the approving person and date. Email delivery (row 12) requires actual inbox receipt; backup restoration (row 22) requires a successful restore into a separate disposable PostgreSQL database; CoR durability and authorization checks require recorded verification against the live service.

## Local automated tests (not production)

| Command | Result | Notes |
| --- | --- | --- |
| `python manage.py check` | | |
| `python manage.py makemigrations --check --dry-run` | | |
| Focused / full test suite | | |

## Deviations and Free-tier limitations observed

|

## Sign-off

| Role | Name | Date (Asia/Manila) | Decision |
| --- | --- | --- | --- |
| Developer 1 | | | accept / reject |
| Developer 2 | | | accept / reject |
