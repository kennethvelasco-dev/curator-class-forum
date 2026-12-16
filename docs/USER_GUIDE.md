# User Guide — Curator Class Forum

**Audience:** Students and class officers.

**Scope:** This guide covers workflows that actually exist in the current release. Features that are planned but not yet implemented are disclosed as limitations, not described as operational.

**Related documents:** [`DEPLOYMENT.md`](DEPLOYMENT.md), [`ADMIN_GUIDE.md`](ADMIN_GUIDE.md), [`database-schema.md`](database-schema.md).

---

## 1. Account registration

Account registration creates a verified email-based account. It does **not** involve a Certificate of Registration (CoR). CoR submission happens later, when you request to create a class server (`/servers/request/`) or join an existing one (`/servers/join/`).

### Institutional email requirements
- Registration requires an **institutional email address** ending in the configured domain (default: `@iskolarngbayan.pup.edu.ph`).
- The email domain is validated server-side; personal email addresses are rejected.
- Email addresses are normalized (stripped and lowercased) and must be unique.

### Email verification and account creation
1. Go to `/accounts/register/` and enter your institutional email.
2. A verification link is sent to that email. The link expires after **24 hours** and can be used **once**.
3. Opening the link does **not** create an account. You must submit the form on the linked page to:
   - Set your full name
   - Set and confirm a password (validated by Django's password validators)
   - Record privacy consent (consent version 1.0)
4. After successful submission, your email is marked verified and your account is created. You can then sign in at `/accounts/login/`.
5. Login sessions last **14 days**.

### Password setup and consent
- Passwords are stored using Django's password hashing (never plain text).
- Password validation includes uppercase, lowercase, digit, minimum length, common password, and numeric password checks, plus similarity to your user attributes.
- Consent is recorded with a version string (`1.0`) and timestamp. Consent fields are read-only in the Django admin after account creation.

### Current account limitations
- Password reset is **not** implemented.
- Two-factor authentication is **not** implemented.
- Social login is **not** implemented.
- Student number is collected later during the **join request** flow (`/servers/join/`), not during initial account registration.

## 2. Creating or joining a class server (CoR submission)

After signing in with a verified account, you can either request a new class server or request to join an existing active server. Both workflows require uploading a Certificate of Registration (CoR).

### Requesting a new class server
1. Go to `/servers/request/` (`servers:server_request`).
2. Provide:
   - **Proposed server name** (class or program name)
   - **Section** (optional)
   - **Certificate of Registration (PDF)** — PDF only, maximum 6 MB
3. Submit the form. Your request is stored as `pending` and sent to Platform Admin for review (there is no server President before a server exists).
4. You can have **at most one pending server request** at a time (enforced by a database constraint).
5. A Platform Admin reviews the request, inspects the private CoR, and approves or rejects it with a mandatory reason. **There is no requester-facing decision-status display and no automatic notification** when a decision is made. Contact the Platform Admin if you need to know the outcome of your request.

### Joining an existing class server
1. Go to `/servers/join/` (`servers:join_request`), also linked from your dashboard as **Join a class server**.
2. Select an active server from the **Class server** dropdown. This dropdown lists active servers (`is_active=True`); there is no separate server browsing or discovery page.
3. Provide the required join-request details:
   - **Class server** — select an active server (you cannot submit a join request if you already have an active membership or a pending join request for that server)
   - **Registered name** — must match the full name on your Curator account
   - **Student number** — required
   - **Subject codes** — enter one or more subject codes (one per line or comma-separated; official subject codes from your CoR are recommended)
   - **Certificate of Registration (PDF)** — PDF only, maximum 6 MB
4. Submit the form. Your request is stored as `pending` and reviewed by the target server's **active President** (not Platform Admin).
5. On approval, your membership is activated and your approved subject codes grant access to the matching subject channels. As with server creation requests, there is no requester-facing decision-status page or automatic join-request decision notification; contact the server's President if you need to know the outcome.

### CoR upload requirements and cleanup
- **PDF only.** The server validates file structure using `pypdf`, not just the filename or browser MIME type.
- **Maximum 6 MiB.**
- Before uploading, **mask (block out) your personal contact number** on your CoR. Both `/servers/request/` and `/servers/join/` display this instruction.
- Filenames are stored as random UUIDs, not your original filename.
- CoR documents are stored in private storage (never public URLs). After an approval/rejection decision (for either server-creation or join requests), CoR file cleanup is scheduled via `transaction.on_commit`: it runs synchronously after the decision transaction commits and may complete within the same decision request. It is not background processing. Retry pending cleanup with `python manage.py cleanup_pending_cor_files`.

## 3. Channel navigation

### How users access servers and channels
1. Sign in at `/accounts/login/`.
2. Your dashboard (`/accounts/dashboard/`) lists your active server memberships and your role in each (Student, Officer, or President).
3. Switch your active server context using the server switcher on the dashboard (`/servers/switch/`, POST only).
4. From your dashboard, you can open **Rules**, **Announcements**, and **Subject channels** for your active server. To open the server's **Calendar**, open any accessible subject channel and select **Class Calendar**, or go directly to `/channels/calendar/`.

### Membership and authorization restrictions
- Access to channels and server resources is checked **on the server**, never merely hidden in the UI. If you are not an active member of a server, you cannot access its channels.
- A user may belong to multiple class servers, but has one active server context at a time.
- Channel access depends on your membership status, role, and the channel type:
  - **Default channels** (Announcements, Calendar, Rules) are accessible to all active members of the server, even without approved subject enrollments.
  - **Subject channels** are accessible to Students based on approved membership subject enrollments; active Officers and Presidents can access all channels in their server.
- President and Officer are **server-membership roles**, not global roles. Being a President in one server does not grant privileges in another.

### What students can do
- View announcement feeds for accessible subject channels and the server.
- Create threads and replies in accessible subject channels (with optional anonymous posting — see section 4).
- View the read-only calendar for their server.
- View server rules.
- View the member list if they are an active President or Officer of that server.
- Change member roles (President only, for Student/Officer roles on other members).
- Transfer presidency (President only, with password re-authentication).

### What is not yet available
- Dedicated server browsing or discovery directory (active servers are only selectable via the `/servers/join/` form).
- Public or open channels.

## 4. Anonymous posting

### When anonymity is available
- Anonymous posting is available when creating **threads** and **replies** in subject channels.
- In the thread/reply creation form, there is an anonymous posting choice. When selected, your post is published anonymously.

### What remains accountable or visible
- **Your authorship is recorded in the database** even when a post is displayed as anonymous. The `Thread.author` and `Reply.author` foreign keys record the actual author.
- **Authorship disclosure is strictly gated and audited** (`/moderation/reports/<report_id>/view-authorship/`):
  - Authorship can only be revealed for a **reported anonymous reply** (there must be an existing `ContentReport` targeting an anonymous reply; unflagged posts and threads cannot be revealed through this endpoint).
  - The viewer must submit a **non-empty written justification (`reason`)**.
  - Only the server's active **President** (when not platform staff), or a **Platform Admin** (`is_staff=True`, `is_active=True`) **when at least one open abuse-of-authority report exists for that server** (selecting that open report in the form), can reveal authorship. A President who is also platform staff is subject to the Platform Admin check and likewise requires an open abuse-of-authority report.
  - Holding the server-scoped Officer role alone does not grant permission to reveal anonymous authorship. Access is restricted to an authorized active President or an active Platform Admin, subject to the applicable report and authorization requirements. Regular Students cannot reveal authorship.
  - Each authorship view records an audit entry (`AUTHORSHIP_VIEWED`) in `ModerationAuditLog` with the viewer, reason, and timestamp, and sends an in-app notification to the reply author (`"Your identity was viewed for an anonymous reply."`) without disclosing who viewed it.
- **Thread authors** can see their own moderation reason on a thread; non-authors see an empty string.
- **Reply authors** can see their own moderation reason on a reply; non-authors see an empty string.

### What anonymous posting does NOT protect against
- Anonymous posting is a **display-layer** protection for other students, not a guarantee of anonymity from authorized moderators/administrators in reported-content investigations.
- Do not post content assuming administrators cannot identify you when a reply is reported. Authorship views and audit records exist specifically to enable accountable moderation investigations.

## 5. Announcement tags

### Available tags (categories)
Announcements use the following tags, stored as `AnnouncementTag` on the `Announcement` model:

| Tag | Label | Behavior |
|---|---|---|
| `class_status` | Class Status | Requires a class status (Held / Not Held / Rescheduled). Calendar-eligible. |
| `assignment` | Assignment | Calendar-eligible; requires event date and time. |
| `quiz` | Quiz | Calendar-eligible; requires event date and time. |
| `exam` | Exam | Calendar-eligible; requires event date and time. |
| `activity` | Activity | Calendar-eligible; requires event date and time. |
| `deadline` | Deadline | Calendar-eligible; requires event date and time. |
| `event` | Event | Calendar-eligible; requires event date and time. |
| `learning_material` | Learning Material | No schedule required. |
| `general` | General | No schedule required. |

### Calendar-eligible tags
Tags in the `CALENDAR_TAGS` set (`class_status`, `assignment`, `quiz`, `exam`, `activity`, `deadline`, `event`) require both an event date and event time, and their events appear in the server's read-only calendar. `learning_material` and `general` announcements have no schedule and do not appear in the calendar.

### Tag behavior
- `class_status` announcements require a class status value; other tags must not have a class status.
- Event date and time must be provided together (or both left blank).
- Announcements are associated with a **subject channel** (not the server-wide Announcements channel), and are visible to members who can access that subject channel.
- Announcements can be created and edited by active Presidents and Officers of the server.
- Published and edited announcements trigger notifications to eligible recipients (`announcement_published` and `announcement_edited` notification kinds).

### Unavailable functionality
- There is no separate "tag management" interface for administrators; tags are fixed model choices.
- Announcement scheduling (future-dated publishing) is not implemented; announcements are published immediately on creation.
- Recurring announcements are not supported.

## 6. Calendar

### Calendar navigation and access
- **From a subject channel:** Open an accessible subject channel and select **Class Calendar**.
- **Calendar selection route:** `/channels/calendar/` (`channels:calendar_index`) lets you choose an accessible server before opening its calendar (if you belong to exactly one server with a calendar channel, it redirects directly).
- **Direct server calendar route:** `/channels/<server_id>/calendar/` (`channels:calendar`).
- The calendar is **read-only**. It displays announcement-based events (class status changes, assignments, quizzes, exams, activities, deadlines, events) drawn from subject channels you can access.
- **Views:** `month` (default) and `week`, selectable via the `?view=` query parameter.
- **Navigation:** Previous/next period links and a month/week toggle are provided.
- **Access without subject enrollments:** Because `Calendar` is a default server channel, any active member of an active server can access `/channels/calendar/` and `/channels/<server_id>/calendar/` even if they have no approved subject enrollments. However, a Student with no approved subject enrollments has no accessible subject channels, so the calendar will display no subject events. Non-members receive `Http404`.

### Read-only interface and class-event cancellation
- The calendar interface itself is strictly **read-only**: there are **no editing, scheduling, creation, or cancellation buttons** on the calendar page.
- Calendar events are synchronized from announcements with calendar-eligible tags and event dates/times (see section 5).
- **Class-event cancellation:** Active Presidents and Officers can edit a `class_status` announcement (`/announcements/<server_id>/announcements/<announcement_id>/edit/`) and change its class status to **`Not Held`** (or publish a `class_status` announcement with **`Not Held`**). That updates the corresponding calendar event to **`Cancelled`** on the calendar view. Setting the class status back to `Held` or `Rescheduled` returns the calendar event to `Scheduled`.

## 7. Troubleshooting

### Registration and verification
| Problem | Likely cause | What to do |
|---|---|---|
| "Use your institutional email address" error | Email domain doesn't match `@iskolarngbayan.pup.edu.ph` | Use your institutional email. Contact your registrar if you don't have one. |
| Verification email not received | Console email backend (local dev) or SMTP not configured | In development, check the runserver console for the verification link. In production, confirm SMTP delivery with an actual test send. |
| "Registration link is invalid or expired" | Link expired (24-hour TTL) or already used | Restart registration at `/accounts/register/` to request a new link. Expired links do not permanently reserve an email. |
| Cannot log in after registration | Email not verified or account deactivated | Complete the registration verification flow. If your account was deactivated by an administrator, contact platform support. |
| "Invalid email or password" | Wrong credentials, inactive account, or unverified email | Confirm you completed verification. Passwords are case-sensitive. |

### Access restrictions
| Problem | Likely cause | What to do |
|---|---|---|
| "You do not have an active membership in that server" | You're not a member, or your membership is left/removed | Contact the server's President or an administrator. |
| 404 on a channel URL | You lack access to that channel or server | Channel access is enforced server-side. A 404 is returned for unauthorized access. |
| Cannot create a thread/reply | You're not an active member of the channel's server | Verify your membership status on your dashboard. |
| 404 on `/channels/calendar/` or `/channels/<server_id>/calendar/` | You are not an active member of the server identified in that URL, or that server is inactive | Check that you are an active member of the specific server identified in the calendar URL; membership in a different server does not grant access. Confirm the server is active and you are using the correct calendar link. |
| Calendar opens with no subject events | You have no approved subject enrollments, or no scheduled events exist in that period | Confirm your approved subject enrollments or check announcements in your subject channels. |

### Unavailable features (disclosed)
| Feature | Status |
|---|---|
| Password reset | Not implemented |
| Two-factor authentication | Not implemented |
| Social login | Not implemented |
| Calendar event editing/scheduling | Not implemented (calendar is read-only, announcement-driven) |
| Dedicated server browsing/discovery page | Not implemented (active servers are selectable in `/servers/join/`) |
| Public channels | Not implemented |
| Global President/Officer role | Not implemented (roles are server-scoped only) |

If you encounter a problem not covered here, contact your class officer or platform administrator with details of what you were trying to do and any error message shown.
