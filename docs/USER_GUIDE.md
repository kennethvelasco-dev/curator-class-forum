# User Guide — Curator Class Forum

**Audience:** Students and class officers.

**Scope:** This guide covers workflows that actually exist in the current release. Features that are planned but not yet implemented are disclosed as limitations, not described as operational.

**Related documents:** [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md), [`docs/ADMIN_GUIDE.md`](docs/ADMIN_GUIDE.md), [`docs/database-schema.md`](docs/database-schema.md).

---

## 1. Student registration with CoR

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

### CoR-backed server request workflow
After signing in with a verified account, you can request a class server:

1. Go to `/servers/request/` (`servers:server_request`).
2. Provide:
   - **Proposed server name** (class or program name)
   - **Section** (optional)
   - **Certificate of Registration (PDF)** — PDF only, maximum 6 MB
3. Submit the form. Your request is stored as `pending` and sent to Platform Admin for review.
4. You can have **at most one pending server request** at a time (enforced by a database constraint).
5. An Admin reviews the request, inspects the private CoR, and approves or rejects it with a mandatory reason. You are notified of the outcome through the request status.

### CoR upload requirements
- **PDF only.** The server validates file structure using `pypdf`, not just the filename or browser MIME type.
- **Maximum 6 MiB.**
- Before uploading, **mask (block out) your personal contact number** on your CoR. The join-request upload form includes this instruction.
- Filenames are stored as random UUIDs, not your original filename.
- CoR documents are stored in private storage (never public URLs). After an approval/rejection decision, the CoR file is scheduled for deletion (cleanup runs via `transaction.on_commit` after the decision commits); it is not deleted synchronously in the same request.

### Current limitations
- Password reset is **not** implemented.
- Two-factor authentication is **not** implemented.
- Social login is **not** implemented.
- Student number is collected during the **join request** flow (not during initial registration).

## 2. Channel navigation

### How users access servers and channels
1. Sign in at `/accounts/login/`.
2. Your dashboard (`/accounts/dashboard/`) lists your active server memberships and your role in each (Student, Officer, or President).
3. Switch your active server context using the server switcher on the dashboard (`/servers/switch/`, POST only).
4. From your dashboard, you can access channels for your active server, including:
   - **Announcements** channel — server-wide announcement feed
   - **Calendar** — read-only calendar of scheduled events
   - **Rules** — server rules
   - **Subject channels** — per-subject discussion and announcements

### Membership and authorization restrictions
- Access to channels and server resources is checked **on the server**, never merely hidden in the UI. If you are not an active member of a server, you cannot access its channels.
- A user may belong to multiple class servers, but has one active server context at a time.
- Channel access depends on your membership status and the channel type:
  - Default channels (Announcements, Calendar, Rules) are accessible to active members.
  - Subject channels are accessible based on membership subject enrollment.
- President and Officer are **server-membership roles**, not global roles. Being a President in one server does not grant privileges in another.

### What students can do
- View announcement feeds for accessible subject channels and the server.
- Create threads and replies in accessible subject channels (with optional anonymous posting — see section 3).
- View the read-only calendar for their server.
- View server rules.
- View the member list if they are an active President or Officer of that server.
- Change member roles (President only, for Student/Officer roles on other members).
- Transfer presidency (President only, with password re-authentication).

### What is not yet available
- Server browsing or discovery for servers you are not a member of.
- Public or open channels.

## 3. Anonymous posting

### When anonymity is available
- Anonymous posting is available when creating **threads** and **replies** in subject channels.
- In the thread/reply creation form, there is an anonymous posting choice. When selected, your post is published anonymously.

### What remains accountable or visible
- **Your authorship is recorded in the database** even when a post is displayed as anonymous. The `Thread.author` and `Reply.author` foreign keys record the actual author.
- **Authorized administrators can reveal authorship:**
  - An active President of the server can view the authorship of an anonymous reply (via `/moderation/reports/<report_id>/view-authorship/`).
  - A Platform Admin can view authorship when an open abuse-of-authority report exists for that server.
  - Each authorship view is recorded as an audit entry (`AUTHORSHIP_VIEWED`) in `ModerationAuditLog` with the viewer, reason, and timestamp.
- **Thread authors** can see their own moderation reason on a thread; non-authors see an empty string.
- **Reply authors** can see their own moderation reason on a reply; non-authors see an empty string.

### What anonymous posting does NOT protect against
- Anonymous posting is a **display-layer** protection for other students, not a guarantee of anonymity from administrators.
- Do not post content assuming administrators cannot identify you. Authorship views and audit records exist specifically to break anonymity in moderation contexts.

## 4. Announcement tags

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
- Published announcements trigger a notification to recipients (`announcement_published` notification kind).

### Unavailable functionality
- There is no separate "tag management" interface for administrators; tags are fixed model choices.
- Announcement scheduling (future-dated publishing) is not implemented; announcements are published immediately on creation.
- Recurring announcements are not supported.

## 5. Calendar

### Calendar access and behavior
- **URL pattern:** `/channels/<server_id>/calendar/` (`channels:calendar`)
- **Calendar selection:** `/channels/calendar/` (`channels:calendar_index`) — select an accessible server before opening its calendar. If you belong to exactly one server with a calendar channel, you are redirected directly.
- The calendar is **read-only**. It displays announcement-based events (class status changes, assignments, quizzes, exams, activities, deadlines, events) drawn from subject channels you can access.
- **Views:** `month` (default) and `week`, selectable via the `?view=` query parameter.
- **Navigation:** Previous/next period links and a month/week toggle are provided.
- **Access:** You must be an active member of the server and able to access its calendar channel. Access is enforced server-side (`Http404` for unauthorized access).

### Route pattern
- Server calendar: `/channels/<server_id>/calendar/` — named `channels:calendar`
- Calendar server selection: `/channels/calendar/` — named `channels:calendar_index`

### Read-only disclosure
- The calendar is **read-only**. There are **no editing, scheduling, or event-creation capabilities** in the calendar interface itself.
- Calendar events are derived from announcements with calendar-eligible tags and event dates/times. To add an event, create an announcement with a calendar-eligible tag in an accessible subject channel (see section 4).
- There is no calendar-event cancellation workflow in the current release; calendar events cannot be cancelled through the calendar UI or any moderation workflow.

## 6. Troubleshooting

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
| Cannot see the calendar | No calendar channel access or no accessible subject channels | Confirm your membership and subject enrollments. |

### Unavailable features (disclosed)
| Feature | Status |
|---|---|
| Password reset | Not implemented |
| Two-factor authentication | Not implemented |
| Social login | Not implemented |
| Calendar event editing/scheduling | Not implemented (calendar is read-only) |
| Server browsing/discovery | Not implemented |
| Public channels | Not implemented |
| Global President/Officer role | Not implemented (roles are server-scoped only) |

If you encounter a problem not covered here, contact your class officer or platform administrator with details of what you were trying to do and any error message shown.
- Server creation requests are reviewed by Platform Admin, not by a President (there is no President yet before a server exists).