# Issue #52 Regression Suite — Implementation and Execution Record

**Baseline:** `c8ec5e29bdc7629a47f0884ee17d1badcf37c8ff` (`dev`)
**Scope:** Test-only additions for regression verification. No production code or migrations are changed by this patch.
**Status:** Implementation patch prepared; runtime verification remains pending.

## Files added

| File | Purpose |
|---|---|
| `core/test_deploy_check.py` | Runs `check --deploy` in a sanitized subprocess and verifies a weak-secret positive control. |
| `core/test_anonymity_leak_sweep.py` | Tests real thread, notification, moderation, audit, and dashboard views for anonymous-author identity leakage. The canary student number is persisted on a `JoinRequest`; expected HTTP statuses are asserted before response content and headers are checked. |
| `core/test_route_permission_matrix.py` | Requires exact named-route classification and successful URL reversal; exercises representative authentication, Admin, President, Officer, cross-server, CSRF, and HTTP-method boundaries. |
| `apps/servers/test_cor_decision_paths.py` | Adds real-view CoR decision and resubmission checks, pending-file preservation checks, and executable traceability to existing CoR regression tests. |
| `docs/regression/issue-52-regression-report.md` | This evidence and scope record. |

## Corrections applied to the first draft

1. **No vacuous anonymity canary:** the custom student-number token is stored on an actual `JoinRequest`, because the User model has no student-number field.
2. **No ignored HTTP failures:** anonymity tests assert the expected success, redirect-followed, or 404 status. Unexpected 400/500 responses fail rather than silently skipping the leak assertion.
3. **Positive control is HTTP-level:** the named thread must return HTTP 200 and render the canary name. A service-only fallback is not accepted.
4. **Response coverage includes headers:** all canary tokens are checked in response bodies and headers for every tested surface, including expected 404 responses.
5. **Permission assertions are exact:** authenticated unauthorized users must receive the route's expected 403/404; authorized actors must receive 200. Broad `(200, 302)` success allowances were removed.
6. **Route registry is strict:** newly added and stale route declarations both fail the registry test. Every discovered named application route must reverse successfully using its declared arguments.
7. **CoR P3/P4 use the decision HTTP endpoint:** the test checks the redirect, final decision state, cleared database reference, cleanup status, physical file absence, and membership outcome.
8. **CoR P9/P10 exercise real views:** resubmission posts through `servers:join_request`; pending-file preservation uses the President queue and another user's dashboard rather than ORM reads alone.
9. **Traceability is executable:** each P1–P10 reference resolves to a real `TestCase` method discoverable by Django's unittest loader. Non-empty descriptive strings are no longer accepted as evidence.
10. **Scope remains constrained:** no production behavior, schema, migration, dependency, CI workflow, or Issue #50 deployment file is changed.

## Verification status

| Check | Result |
|---|---|
| Patch content review | Completed in this preparation pass |
| Python syntax compilation (`compileall`) | Passed for all five added files |
| `git apply --check` against `c8ec5e2` | Pending execution in the user's repository |
| Focused Issue #52 tests on PostgreSQL | Not run in this environment |
| Full repository suite on PostgreSQL | Not run in this environment |
| `python manage.py check --deploy --fail-level ERROR` | Not re-run in this preparation pass |

Do not interpret this report as evidence that the tests pass. Record actual commands, counts, skips, errors, environment versions, and final commit SHA after running the suite on the Issue #52 branch.

## Existing coverage referenced

- P1/P2: `AdminServerRequestPhysicalDeletionTests` in `apps.servers.test_admin_server_request_review`.
- P6: `AdminServerRequestCleanupTests.test_cleanup_failure_keeps_decision_and_retryable_status`.
- P7: `AdminServerRequestConcurrencyTests.test_concurrent_decisions_commit_only_one_choice` (PostgreSQL-only concurrency behavior).
- P8: `JoinRequestServiceTests.test_null_cor_reference_uses_existing_cleanup_without_storage`; migration backfill coverage remains in `CorCleanupMigrationTests`.

The traceability test imports and checks the referenced test methods. It does not substitute for executing them.

## Remaining product and acceptance decisions

- FR-030 and FR-031 remain Not implemented where the current product scope has no corresponding completed feature; regression tests must not mark them verified.
- FR-041 remains unresolved pending Product Owner interpretation of logical deletion and retention.
- The PostgreSQL-only concurrency path must be run on the configured disposable PostgreSQL test database. SQLite is not evidence for row-lock behavior.
- Issue #52 is not complete until the full suite, focused security tests, deploy check, and evidence report are executed against the final branch commit.
