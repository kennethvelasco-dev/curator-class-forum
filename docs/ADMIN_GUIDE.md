# Administrator Guide — Curator Class Forum

**Audience:** Platform administrators (staff/superuser accounts).

**Scope:** This guide covers workflows that are actually implemented in the repository. It does not describe planned or future-sprint functionality. Where a workflow is not implemented, that limitation is stated explicitly.

**Related documents:** [`DEPLOYMENT.md`](DEPLOYMENT.md), [`USER_GUIDE.md`](USER_GUIDE.md), [`database-schema.md`](database-schema.md), [`production-deployment-runbook.md`](production-deployment-runbook.md).

---

## 1. Administrator access

### Authentication and access requirements
Platform administration is performed through Django staff/superuser accounts on the custom email-based `User` model (`AUTH_USER_MODEL = "accounts.User"`).

- **Admin URL:** `/admin/` (Django administration)
- **Login:** email and password at `/accounts/login/` (the Django admin uses a customized email-based authentication form)
- **Authorization:** Active platform staff (`is_staff=True`, `is_active=True`) are Platform Admins. Server membership roles (Student, Officer, President) are **server-scoped** and never grant Platform Admin privileges.
- **Superuser:** `is_superuser=True` grants full Django admin access. Create one with `python manage.py createsuperuser`.

### Administrative interfaces and URLs

| Interface | URL path | URL name | Required authorization |
|---|---|---|---|
| Django admin | `/admin/` | `admin:index` | Active staff/superuser |
| Server request review queue | `/servers/admin/server-requests/` | `servers:admin_server_request_queue` | Active staff (`admin_required`) |
| Server request decision | `/servers/admin/server-requests/<id>/decision/` | `servers:decide_server_request` | Active staff (`admin_required`, POST only) |
| Account management (deactivate/restore) | `/accounts/admin/accounts/` | `accounts:admin_account_management` | Active staff (`admin_required`) |
| Platform admin audit feed | `/moderation/audit-log/` | `moderation:admin_audit_log` | Active staff |
| Server-scoped audit log | `/moderation/servers/<id>/audit-log/` | `moderation:audit_log` | Active President of that server. A President who is also platform staff (`is_staff=True`) is checked under the admin branch (admin check runs first) and requires an open abuse-of-authority report for that server; Platform Admins require an open abuse-of-authority report. |
| Abuse-of-authority dashboard | `/moderation/admin/authority-reports/` | `moderation:authority_report_dashboard` | Active staff |
| Authority report detail | `/moderation/admin/authority-reports/<id>/` | `moderation:authority_report_detail` | Active staff |
| Admin server deletion | `/servers/admin/servers/<id>/delete/` | `servers:admin_delete_server` | Active staff (`admin_required`) |
| Admin channel inspection | `/moderation/admin/servers/<id>/channels/` | `moderation:admin_server_channels` | Active staff |
| Admin channel threads | `/moderation/admin/servers/<id>/channels/<cid>/threads/` | `moderation:admin_channel_threads` | Active staff |
| Admin thread detail | `/moderation/admin/threads/<id>/` | `moderation:admin_thread_detail` | Active staff |

Staff/superuser authorization boundaries:
- Platform Admin is a **global** user flag (`is_staff`), not a server membership role.
- President/Officer are **server-membership** roles and do not grant access to platform admin views unless the user also has `is_staff=True`.
- Some moderation views (server-scoped audit log, report queue) are accessible to active Presidents of that server without `is_staff`.

## 2. Server request approvals

Students submit CoR-backed class server creation requests at `/servers/request/` (`servers:server_request`). Platform Admins review and decide them.

### Viewing pending requests
- URL: `/servers/admin/server-requests/` (`servers:admin_server_request_queue`)
- Shows all `ServerRequest` rows with `status = pending`, ordered by creation time.
- Each request displays the proposed name, section (`Not provided` if blank), requester's full name, institutional email, submission timestamp (`created_at`), a link to inspect the CoR (if present), and a decision form (Approve/Reject with a mandatory reason).

### Inspecting request details and CoR documents
- Every item in this queue has `status = pending`. `decision_reason`, `reviewed_by`, and `reviewed_at` are populated on the `ServerRequest` record only after a decision is recorded and are not displayed in the pending queue.
- **CoR document inspection:** Active staff can inspect a pending server request's private CoR at `/servers/request/<request_id>/cor/` (`servers:server_request_cor`).
  - Requires authentication, email verification, and `is_active and is_staff`.
  - Only pending requests are served; decided requests are not available through this view.
  - The document is streamed as a buffered PDF (`Content-Disposition: inline`, `Cache-Control: private, no-store`). No public URL or storage reference is exposed.
  - The storage key is never exposed as a public URL.

### Approving or rejecting requests
- URL: `/servers/admin/server-requests/<request_id>/decision/` (`servers:decide_server_request`)
- Method: POST only
- Form fields: `decision` (Approve/Reject), `decision_reason` (mandatory, non-empty text)
- Authorization: Active staff (`admin_required`)
- On approval: the server request status is set to `approved`, a class `Server` is created from the request (`created_server`), the requester receives an active `President` `Membership`, default channels (`Announcements`, `Calendar`, `Rules`) are created, and the reviewer, review time, and decision reason are recorded.
- On rejection: the status is set to `rejected`, the decision reason and reviewer are recorded. No server is created.

### Restrictions and cleanup behavior
- **Mandatory reason:** A non-empty `decision_reason` is required for both approve and reject decisions. Both the form and the service validate this server-side.
- **CoR cleanup after decision:** The `cor_cleanup_status` lifecycle tracks CoR file deletion after a decision. When a decision is recorded, `cor_cleanup_status` is set to `pending` and `apps.servers.services.cor_cleanup.attempt_cor_cleanup()` is registered via `transaction.on_commit(..., robust=True)`. Cleanup runs synchronously after the decision transaction commits (typically completing within the same request, not in a background worker) and clears `cor_file` only after verified deletion or absence. Failures remain retryable (`pending`, or `processing` claims older than 30 minutes) via `python manage.py cleanup_pending_cor_files`.
- **Decided requests are immutable:** Model saves reject changing a decided request's status or CoR key. `QuerySet.update()`, bulk operations, raw SQL, and shell mutation bypass this guard and are unsupported for decided-key changes.
- **One pending request per requester:** A database constraint enforces at most one pending `ServerRequest` per requester.

## 3. Join-request review (President)

Join-request review is handled by the active President of each server, not Platform Admin.

### Viewing pending join requests
- URL: `/servers/join/queue/` (`servers:join_request_queue`)
- Authorization: Verified user who is an active President of at least one server. Authenticated non-Presidents receive HTTP 403.
- Shows all pending `JoinRequest` rows for the President's server(s), ordered by creation time.
- Each item shows the requesting student's full name, student number, target server (with section if set), submission timestamp, submitted subject codes, a `View CoR` link, and a decision form (Approve/Reject with mandatory reason; optional `Student`/`Officer` returning-member role).

### Deciding a join request
- URL: `/servers/join/<request_id>/decision/` (`servers:decide_join_request`)
- Method: POST only
- Form fields: `decision` (Approve/Reject), `decision_reason` (mandatory, non-empty text), `membership_role` (`Student` or `Officer`; optional in the form, required when approving a returning member)
- Authorization: Active President of the request's server (approving also requires the server to be active)
- On approval: for first-time members, a `Membership` is created with role `Student` (passing `Officer` is rejected); for returning members (`left` or `removed`), the President must select `Student` or `Officer` to reactivate the membership. Approved subject entries from the request replace the membership's `MembershipSubject` enrollments, and the CoR cleanup lifecycle is started.
- On rejection: the status is set to `rejected`, the decision reason and reviewer are recorded. No membership is created or updated.
- **Mandatory reason:** A non-empty `decision_reason` is required for both approve and reject decisions. Both the form and the service validate this server-side.
- **CoR cleanup after decision:** `cor_cleanup_status` is set to `pending` (or `not_required` if no CoR reference is stored) and `attempt_cor_cleanup()` is invoked via `transaction.on_commit(..., robust=True)` synchronously after the decision transaction commits. Retry pending cleanup with `python manage.py cleanup_pending_cor_files`.

### Inspecting a join request's CoR
- URL: `/servers/join/<request_id>/cor/` (`servers:join_request_cor`)
- Serves the private CoR of a pending join request to its server's active President.
- Unauthenticated or email-unverified users receive HTTP 403; non-Presidents of that server, non-pending requests, or missing files receive HTTP 404.
- Only pending requests are served; the document is streamed as a buffered PDF attachment (`Content-Disposition: attachment; filename="join-request-cor.pdf"`, `Cache-Control: private, no-store`).

## 4. Account deactivation and restoration

### Implemented workflow
Account deactivation and restoration **are implemented** through the Platform Admin account management view and backing services.

- **URL:** `/accounts/admin/accounts/` (`accounts:admin_account_management`)
- **Authorization:** Active staff (`admin_required`)
- **GET:** Lists all accounts with email, full name, active status, and staff status.
- **POST:** Toggles `is_active` for a single target account. Requires `target_user_id`, `action` (`deactivate` or `restore`), and a non-empty `reason`.

### Backing services
- `apps.accounts.services.deactivate_account(user_id=..., actor=..., reason=...)` — sets `is_active=False`, rotates `session_auth_version` (invalidating pre-deactivation sessions), records a `ModerationAuditLog` entry with `action=ACCOUNT_DEACTIVATED`, and best-effort invalidates database-backed sessions. Refuses to deactivate the acting admin or the last active platform administrator.
- `apps.accounts.services.restore_account(user_id=..., actor=..., reason=...)` — sets `is_active=True`, records a `ModerationAuditLog` entry with `action=ACCOUNT_RESTORED`. Does not roll back `session_auth_version`, so pre-deactivation sessions remain invalid.

### Authorization boundaries
- Cannot deactivate or restore your own account.
- Cannot deactivate the last active platform administrator.
- Requires a non-empty reason for both actions.
- Each action is audited in `ModerationAuditLog`.

### What is NOT part of this workflow
- There is no separate "account deletion" (hard delete) endpoint; deactivation sets `is_active=False` and preserves the row.
- `is_active` on the `User` model is a Django auth flag. The deactivation/restoration workflow above is the supported administrator procedure for toggling it; it is not merely a database field flip — it includes reason logging, audit recording, session invalidation, and admin-protection guards.

## 5. Audit log inspection

### Audit model
`apps.moderation.models.ModerationAuditLog` records moderation and platform events:

| Field | Description |
|---|---|
| `actor` | FK to `User` who performed the action |
| `server` | FK to `Server` (nullable; platform-level events have `server_id=NULL`) |
| `thread` / `reply` | Content target (nullable) |
| `report` | FK to `ContentReport` (nullable) |
| `authority_report` | FK to `AbuseOfAuthorityReport` (nullable) |
| `action` | `AuditAction` choice: `hidden`, `removed`, `authorship_viewed`, `account_deactivated`, `account_restored`, `server_deleted` |
| `reason` | Text reason for the action |
| `event_key` | Unique event identifier (e.g., `account-deactivated:<pk>:<uuid>`, `server-deleted:<id>`) |
| `created_at` | Timestamp |

### What administrators can inspect

**Server-scoped audit log** — `/moderation/servers/<server_id>/audit-log/` (`moderation:audit_log`):
- Accessible to active Presidents of that server (when not `is_staff=True`). A President who is also platform staff (`is_staff=True` and `is_active=True`) is checked under the Platform Admin branch first and, like other Platform Admins, can access the server-scoped audit log only when an open abuse-of-authority report exists for that server.
- Shows server-scoped events (content hidden/removed, authorship viewed, and server deletion) for that server.
- Paginated (50 per page), filterable by action.
- Action filter choices: `hidden`, `removed`, `authorship_viewed`, `account_deactivated`, `account_restored`, `server_deleted`.

**Platform admin audit feed** — `/moderation/audit-log/` (`moderation:admin_audit_log`):
- Accessible to active staff (`admin_required`).
- Always includes platform-level events (account deactivated/restored with `server_id=NULL`).
- Includes server events only for servers with open abuse-of-authority reports (admin-scoped per FR-026/UC-07 alignment).
- Does not include content titles in the global feed (`include_titles=False`).

### Filtering, access boundaries, and limitations

- **Action filtering:** Both views support a `?action=` query parameter filtered against valid `AuditAction` values.
- **Pagination:** 50 entries per page.
- **Platform vs server scope:** `NULL server_id` alone is never treated as "platform." Platform classification requires both an account-lifecycle action (`account_deactivated`/`account_restored`) and a null server FK.
- **Server-deleted rows:** Server deletion is logical (`is_active=False`); the server row is retained, so the `server` FK remains valid. The model uses `on_delete=models.SET_NULL` as a fallback for hard-deleted server rows; in that case the server identity is recovered from the `event_key` format `server-deleted:<id>`.
- **Implemented audit records:** Content moderation (hide/remove), authorship viewing, account deactivation/restoration, server deletion.
- **Not implemented:** There is no separate general-purpose "admin action audit log" covering every administrative operation (e.g., server request decisions are recorded via `decision_reason`/`reviewed_by` on the request row, not as `ModerationAuditLog` entries). Server request approval/rejection reasoning is stored on `ServerRequest.decision_reason` and `JoinRequest.decision_reason`, not in the audit log.

### Related moderation interfaces
- **Content report queue:** `/moderation/servers/<server_id>/reports/` (`moderation:report_queue`) — non-archived content reports for an active server, accessible to active Presidents/Officers and (with an open authority report) Platform Admins.
- **Report decision:** `/moderation/reports/<report_id>/decide/` (`moderation:decide_report`) — record hide/remove outcome with reason.
- **Abuse-of-authority reports:** `/moderation/servers/<server_id>/abuse-of-authority/` (`moderation:report_abuse_of_authority`) — submit; `/moderation/admin/authority-reports/` — platform dashboard; `/moderation/admin/authority-reports/<id>/` — resolve with note.
- **Authorship viewing:** `/moderation/reports/<report_id>/view-authorship/` (`moderation:view_authorship`) — reveal reported anonymous reply authorship with a mandatory reason and audit recording (for an active server's non-staff President, or a Platform Admin when an open abuse-of-authority report exists for that server).
- The `admin_required` decorator redirects anonymous users to login and returns HTTP 403 for authenticated non-staff users.
