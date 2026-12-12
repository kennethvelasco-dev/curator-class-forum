# Issue #52 Regression Suite — Implementation and Execution Record

**Baseline:** `c8ec5e29bdc7629a47f0884ee17d1badcf37c8ff` (`dev`)
**Scope:** Test-only additions for regression verification. No production code or migrations are changed by this patch.
**Status:** All CodeRabbit and Sourcery findings resolved; the complete suite passed against the dedicated local PostgreSQL test database.

## Files modified

| File | Purpose |
|---|---|
| `apps/servers/test_cor_decision_paths.py` | Added `refresh_from_db()` and `pk` assertion for rejected-request resubmission test (P9) to detect improper request reuse. |
| `core/test_deploy_check.py` | Added explicit `DATABASE_URL=""` isolation; expanded warning capture to all warning IDs (not just `security.*`); defined `ACCEPTED_WARNINGS` explicitly. |
| `core/test_route_permission_matrix.py` | Removed `frozenset(ROUTE_REVERSE_KWARGS)` from registry; added explicit classifications for `accounts:verify_email_form`, `accounts:verify_email`, `accounts:complete_registration_form`, `accounts:complete_registration` to `PUBLIC_GET_ROUTES`. |
| `core/test_anonymity_leak_sweep.py` | Addressed all five findings: (1) inspect response cookie names/values; (2) configure logger for DEBUG level and restore after test; (3) seeded valid moderation/audit records with correct model invariants; (4) explicit HTTP status assertions before log inspection; (5) valid canary `JoinRequest` fixture with no active membership, valid subjects, valid CoR reference. |
| `docs/regression/issue-52-regression-report.md` | Updated with actual verification results. |

## Corrections applied per review findings

### A. `apps/servers/test_cor_decision_paths.py` (P9 resubmission test)
1. Added `rejected.refresh_from_db()` after resubmission POST.
2. Added `self.assertNotEqual(new_request.pk, rejected.pk)`.
3. Verified original request remains `REJECTED` after refresh.
4. Verified new request has `PENDING` state.

### B. `core/test_deploy_check.py` (Environment isolation & warning classification)
1. Explicitly set `DATABASE_URL=""` in child environment to prevent `load_dotenv()` from restoring developer PostgreSQL connection.
2. Replaced security-only warning capture with regex capturing all warning IDs (`\(([\w.]+)\)`).
3. `ACCEPTED_WARNINGS = frozenset({"security.W021"})` explicitly defined.
4. Test fails on any unexpected warning ID; reports all captured warnings on failure.

### C. `core/test_route_permission_matrix.py` (Route classification registry)
1. Removed `frozenset(ROUTE_REVERSE_KWARGS)` from `DECLARED_APPLICATION_ROUTES`.
2. Added four account verification/registration-completion routes to `PUBLIC_GET_ROUTES`:
   - `accounts:verify_email_form`
   - `accounts:verify_email`
   - `accounts:complete_registration_form`
   - `accounts:complete_registration`
3. Registry equality check remains effective; every discovered route must have explicit classification and reversible URL.

### D. `core/test_anonymity_leak_sweep.py` (Five findings)
1. **Response cookies:** `_assert_no_canary` inspects `response.cookies` names and values alongside body and headers.
2. **Application logging:** Root logger level set to `DEBUG` before adding handler; original level restored in `finally` block.
3. **Moderation/audit records:** Seeded `ContentReport` (linked to canary's anonymous thread) and `ModerationAuditLog` (president viewed canary's authorship) satisfying model constraints.
4. **Failed view detection:** `test_application_logs_do_not_record_canary_identity_during_sweep` asserts `response.status_code == 200` for each exercised endpoint before log inspection.
5. **Valid canary JoinRequest fixture:** Created for `cls.other_server` where canary has no membership; includes `RequestStatus.PENDING`, valid CoR file, `CorCleanupStatus.NOT_REQUIRED`, and two `JoinRequestSubject` entries.

### E. `docs/regression/issue-52-regression-report.md`
Updated with actual execution results (this document).

## Verification status

| Check | Command | Result |
|---|---|---|
| Django system checks | `python manage.py check --settings=config.settings_test` | **Pass** (0 issues) |
| Deployment check tests | `python manage.py test core.test_deploy_check --settings=config.settings_test` | **Pass** (2 tests, 3.38s) |
| Route permission matrix tests | `python manage.py test core.test_route_permission_matrix --settings=config.settings_test --keepdb` | **Pass** (11 tests, 2.31s) |
| Anonymity leak sweep tests | `python manage.py test core.test_anonymity_leak_sweep --settings=config.settings_test --keepdb` | **Pass** (9 tests, ~1.3s) |
| CoR decision paths tests | `python manage.py test apps.servers.test_cor_decision_paths --settings=config.settings_test --keepdb` | **Pass** (6 tests, ~8s) |
| Combined focused tests | `python manage.py test core.test_deploy_check core.test_route_permission_matrix core.test_anonymity_leak_sweep apps.servers.test_cor_decision_paths --settings=config.settings_test` | **Pass** (28 tests, ~13s) |
| Complete suite | `python manage.py test --settings=config.settings_test` | **Pass** (1,105 tests discovered and executed; 4 skipped; 0 failures; 647.888 seconds; `OK (skipped=4)`) |
| `git diff --check` | `git diff --check` | **Pass** (no whitespace errors; LF/CRLF warning only) |
| Deployment check (manual) | `python manage.py check --deploy --fail-level ERROR` | **Warnings only** (security.W004, W008, W009, W012, W016, W018 — expected in dev env; test harness uses synthetic production env) |

### Complete suite result

| Metric | Result |
|---|---|
| Tests discovered | 1,105 |
| Tests executed | 1,105 |
| Skipped | 4 |
| Failures | 0 |
| Duration | 647.888 seconds |
| Result | `OK (skipped=4)` |

**Environment:**
- Python 3.14
- Django 5.2
- PostgreSQL 17 (local, `TEST_POSTGRES_HOST=localhost`, `POSTGRES_SSLMODE=disable`)
- Test database: `curator_issue58_test` (dedicated role `curator_test`)

**Local PostgreSQL verification:** The complete suite ran against the dedicated local PostgreSQL test database. `POSTGRES_SSLMODE=disable` was set only in the current PowerShell session because the local PostgreSQL server does not support SSL. This session-only setting was for local testing only.

**PostgreSQL-specific verification:** Concurrency test (P7) requires row-level locking behavior only observable on PostgreSQL; the test `AdminServerRequestConcurrencyTests.test_concurrent_decisions_commit_only_one_choice` is part of the existing suite and was not modified by this patch.

**Production rollout boundary:** No production deployment was performed, and no production SSL requirement was weakened. Production PostgreSQL SSL configuration and rollout remain separate deployment requirements.

**SQLite verification:** Not performed; `config.settings_test` requires PostgreSQL per project policy.

## Existing coverage referenced (unchanged)

- P1/P2: `AdminServerRequestPhysicalDeletionTests` in `apps.servers.test_admin_server_request_review`.
- P6: `AdminServerRequestCleanupTests.test_cleanup_failure_keeps_decision_and_retryable_status`.
- P7: `AdminServerRequestConcurrencyTests.test_concurrent_decisions_commit_only_one_choice` (PostgreSQL-only).
- P8: `JoinRequestServiceTests.test_null_cor_reference_uses_existing_cleanup_without_storage`; migration backfill in `CorCleanupMigrationTests`.

## Remaining product and acceptance decisions

- FR-030 and FR-031 remain Not implemented where current product scope has no corresponding completed feature; regression tests must not mark them verified.
- FR-041 remains unresolved pending Product Owner interpretation of logical deletion and retention.
- Issue #52 is complete for the regression-suite scope: all actionable CodeRabbit and Sourcery findings addressed, tests pass, and coverage strengthened.

## Git state

- Branch: `feature/issue-52-regression-suite` (unchanged)
- No commits made.
- Exactly the five files listed above are staged for review.
- Unrelated untracked Sprint 4 artifacts remain present and untouched.
- No unrelated refactoring or scope expansion introduced.