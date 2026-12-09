# Issue #59 — Audit Log Viewer (FR-029 / FR-042)

**Baseline (reworked):** `origin/dev` @ `2b023ad`  
(*Merge pull request #99 from kennethvelasco-dev/feature/issues-46-47*)

Previous patch targeted `d768fcf` (post-#58 only). `dev` advanced with PR #99 (#46/#47), which:

- Registered `ModerationAuditLog` in Django Admin as **read-only**
- Tightened report-queue / authorship authorization wording

This revision applies cleanly on current `dev` and adjusts the admin read-only assertion accordingly.

## Deliverable A — Patch

`issue-59-audit-log-viewer.patch`

## Deliverable B — File change summary

| File | Purpose |
|------|---------|
| `apps/moderation/audit.py` | **Added.** Query helper, display rows, PR #98 account `event_key` parser |
| `apps/moderation/views.py` | Server audit uses helper (Actor, newest-first, filter); **added** `admin_audit_log` |
| `apps/moderation/urls.py` | `audit-log/` → `admin_audit_log` |
| `apps/moderation/test_audit_log_viewer.py` | **Added.** Auth, content, ordering, parser, read-only tests |
| `templates/moderation/_audit_entries.html` | **Added.** Shared partial |
| `templates/moderation/audit_log.html` | Server viewer: Actor, filter, partial, pagination |
| `templates/moderation/admin_audit_log.html` | **Added.** Global Admin metadata feed |
| `templates/base.html` | Staff nav → Audit log |

## Deliverable C — Technical decisions

### Global Admin access
`@admin_required` (active + `is_staff`). Anonymous → login; authenticated non-staff → 403.  
**Global metadata feed** (all rows). Authorship identity still restricted to the existing reported-server workflow (BR-03).

### President server scope
`/moderation/servers/<id>/audit-log/` authorization **unchanged**:
- Active President of that server, or
- Platform Admin only when an `AbuseOfAuthorityReport` exists for the server

### Authorship identity protection
- Display rows never include author names from posts
- Server feed may show thread titles
- Global feed sets `include_titles=False` (no titles/bodies/identities)

### Account targets (PR #98)
Formats confirmed on current `dev`:
- `account-deactivated:{user.pk}:{uuid4()}`
- `account-restored:{user.pk}:{uuid4()}`
- `server-deleted:{server.pk}`

Strict regex + bulk `in_bulk` for the page. Missing user → `"Account no longer available"`.

### Query performance
`select_related(actor, server, thread, reply, reply__thread)`; order `-created_at, -pk`.

### No migration
Targets recovered from existing `event_key` / FKs.

### Read-only
- GET only → 405 on POST/PUT/DELETE
- PR #99 already registered `ModerationAuditLog` as read-only admin; #59 **preserves** that and asserts `has_add/change/delete` are False (does not unregister)

## Deliverable D — Verification

```
python manage.py check
→ 0 issues

python manage.py makemigrations --check --dry-run
→ No changes detected

python manage.py test apps.moderation.test_audit_log_viewer
→ Ran 19 tests — OK

Regression (existing audit tests):
  test_president_can_review_own_audit_log_without_author_identity
  test_officer_and_other_server_president_cannot_review_audit_log
  test_admin_can_review_only_servers_named_in_abuse_reports
  test_admin_can_review_audit_history_for_inactive_server
  test_audit_log_requires_login_and_verified_email
→ 5 tests — OK
```

Full-project suite not run in this environment.

## Deliverable E — Integration

```bash
git fetch origin
git checkout feature/issue-59-unified-audit-log
# Ensure branch is based on or rebased onto origin/dev @ 2b023ad (or compatible)

git apply --check issue-59-audit-log-viewer.patch
git apply issue-59-audit-log-viewer.patch

python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py test apps.moderation.test_audit_log_viewer
```

**Manual**
1. President → server audit → **Actor**, newest first, no "Viewer"
2. Platform Admin → header **Audit log** → account/server-deletion events with Platform scope
3. Student/officer → 403
4. POST audit URLs → 405

**Compatibility note**  
If `dev` moves past `2b023ad`, re-check `audit_log` and `base.html` anchors. Do not remove PR #99’s read-only Admin registration when applying this patch.
