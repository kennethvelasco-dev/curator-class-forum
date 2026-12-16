# Curator — Class Forum

Curator is a Django starter project for a class forum and academic scheduling
platform. The project is organized into focused apps for accounts, servers,
channels, discussions, announcements, and moderation.

## Technology stack

- Python and Django
- Django Templates, HTML, CSS, and JavaScript
- SQLite for local development
- Environment-based configuration with `python-dotenv`
- Philippine local time (`Asia/Manila`)

## Requirements

- Python 3.10+
- pip

## Local setup

From the repository root, create and activate a virtual environment, then
install the project dependencies:

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
python manage.py migrate
python manage.py runserver
```

Open <http://127.0.0.1:8000/> to view Curator. Local verification emails are
printed to the runserver console by the default email backend. Create a
platform administrator with `python manage.py createsuperuser`; the admin is
available at <http://127.0.0.1:8000/admin/>.

Run Django checks and tests with the isolated local PostgreSQL settings:

```powershell
python manage.py check --settings=config.settings_test
python manage.py makemigrations --check --dry-run --settings=config.settings_test
python manage.py test --settings=config.settings_test
```

Do not run Django tests with the default `config.settings` module when it is
configured for a remote database. The test settings require the dedicated
`TEST_POSTGRES_*` variables, reject non-loopback hosts, and do not use the
normal `POSTGRES_*` database credentials. Django creates and removes the
configured test database, so its PostgreSQL role must have `CREATEDB`.

## Routes

- `/` — Curator homepage (`core:home`)
- `/accounts/register/` — requests an institutional email verification link;
  no account password is stored before email ownership is proven
- `/accounts/verify-registration/<registration-id>/<token>/` — completes
  registration with a password and required privacy consent; account creation
  requires a POST, not merely opening the emailed link
- `/accounts/verify/<user-id>/<token>/` — legacy account verification endpoint
- `/accounts/login/` and `/accounts/logout/` — email sign-in and POST-only
  sign-out
- `/accounts/dashboard/` — protected account dashboard for verified users
- `/servers/request/` — verified students submit a CoR-backed class server
  request for Admin review
- `/servers/join/` — verified students select an active server from a dropdown
  and submit a CoR-backed join request for President review (not a dedicated
  browse/discovery page)
- `/servers/request/<request-id>/cor/` — active staff can inspect a request's
  private CoR; the storage key is never exposed as a public URL
- `/servers/admin/server-requests/` — active staff review pending server
  requests; decisions are submitted to
  `/servers/admin/server-requests/<request-id>/decision/`
- `/channels/<server_id>/calendar/` — read-only month/week calendar for
  announcements in the viewer's accessible subject channels
- `/notifications/` — recipient-scoped in-app notification inbox for verified
  users; read-state changes use POST requests
- `/servers/` — server namespace: request, join request, member list, role
  change, presidency transfer, server switch
- `/channels/` — channel namespace: calendar, rules, subject channels,
  thread creation
- `/discussions/` — discussion namespace: thread detail, thread and reply editing
- `/announcements/` — announcement namespace: feed, per-channel announcements,
  create and edit
- `/moderation/` — moderation namespace: content reports, abuse-of-authority
  reports, audit logs, report decisions, authorship viewing
- `/notifications/` — notification namespace: inbox, summary, mark read, open
- `/admin/` — Django administration

Implemented workflows:
- Account registration (email-based, without CoR), email verification, login, logout, dashboard
- CoR-backed server creation requests (verified students) and Admin review/decision
- CoR-backed join requests (verified students select an active server on `/servers/join/`) and President review/decision
- Server membership (Student/Officer/President), member list, role change,
  presidency transfer, active server switching
- Channels (Announcements, Calendar, Rules, Subject), thread creation and replies,
  anonymous posting
- Announcements with tags, calendar-eligible events, editing
- Moderation: content reports, abuse-of-authority reports, audit log, decisions,
  authorship viewing
- Notifications: inbox, summary, mark read, open
- CoR private storage and cleanup (filesystem and Supabase S3 backends)

Not yet implemented:
- Password reset, two-factor authentication, social login
- Calendar event editing or scheduling (calendar is read-only, announcement-driven)
- Dedicated server browsing/discovery page (active servers are selectable only via `/servers/join/`)
- Public channels
- Global President/Officer role (roles are server-scoped only)

## Migration rollback note

Announcement migration `0004_alter_announcement_event_date_and_more` allows
General and Learning Material announcements to have no schedule. Its reverse
migration conservatively stops before changing the schema if any announcement
has a null `event_date` or `event_time`; some databases migrated with the
earlier version of `0002` have a pre-`0004` schema that requires both values.
Before rolling back, back up the database and resolve each incompatible record
through an approved data migration or product-approved disposition. Do not
assign invented dates or times. Retry the rollback only after every remaining
announcement has both schedule values; otherwise leave the migration applied.

## Database schema

Sprint 1 database entities and cardinality are documented in [docs/database-schema.md](docs/database-schema.md). The document distinguishes implemented account models from future sprint models that are intentionally not yet created.

## Configuration

Settings are loaded from environment variables, with values in a local `.env`
file taking precedence over defaults. Set `DJANGO_SECRET_KEY` to a unique,
private value and set `DJANGO_DEBUG=False` outside local development.

| Variable | Default | Description |
| --- | --- | --- |
| `DJANGO_SECRET_KEY` | Local development-only key | Django secret key; required when debug is disabled |
| `DJANGO_DEBUG` | `True` | Enables Django debug mode |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1` | Comma-separated allowed host names |
| `INSTITUTIONAL_EMAIL_DOMAIN` | `iskolarngbayan.pup.edu.ph` | Institutional email domain allowed for account registration |
| `PRIVATE_COR_STORAGE_ROOT` | `../private_cor_storage` in development | Private CoR storage path; relative paths resolve against the project root. Production requires an explicit value. |
| `EMAIL_BACKEND` | Django console backend | Local backend prints verification messages to the console |
| `EMAIL_HOST` | Empty | SMTP host when using Django's SMTP backend |
| `EMAIL_PORT` | `587` | SMTP port |
| `EMAIL_HOST_USER` | Empty | SMTP username |
| `EMAIL_HOST_PASSWORD` | Empty | SMTP password; keep private and out of Git |
| `EMAIL_USE_TLS` | `True` | Whether SMTP uses TLS |
| `EMAIL_TIMEOUT` | `10` | Finite SMTP connection timeout in seconds |
| `DEFAULT_FROM_EMAIL` | `Curator <noreply@localhost>` | Sender address for verification messages |
| `DATABASE_ENGINE` | `sqlite` | Database backend; PostgreSQL must be explicitly selected with `postgresql` |
| `POSTGRES_DB` | `curator_forum` | PostgreSQL application database name |
| `POSTGRES_USER` | `curator_dev` | PostgreSQL user |
| `POSTGRES_PASSWORD` | Empty | PostgreSQL password; keep private and out of Git |
| `POSTGRES_HOST` | `127.0.0.1` | PostgreSQL server host |
| `POSTGRES_PORT` | `5432` | PostgreSQL server port |
| `POSTGRES_CONNECT_TIMEOUT` | `10` seconds | PostgreSQL connect timeout for either configuration path; integer range `1..60`, overrides the URL query value |
| `DATABASE_URL` | Unset | PostgreSQL connection URL; when set, overrides `DATABASE_ENGINE` and the individual `POSTGRES_*` connection values |
| `POSTGRES_TEST_DB` | `curator_forum_test` | Test database name used by `config.settings`; do not use that module for tests against a remote host |
| `POSTGRES_SSLMODE` | `verify-full` for remote hosts; unset for loopback | Explicit PostgreSQL TLS mode; production remote hosts require `verify-full` |
| `POSTGRES_SSLROOTCERT` | Unset | Optional path to the CA certificate used by psycopg |
| `TEST_POSTGRES_HOST` | None | Required test-only host; must be `localhost`, `127.0.0.1`, or `::1` |
| `TEST_POSTGRES_PORT` | None | Required test-only PostgreSQL port |
| `TEST_POSTGRES_DB` | None | Required dedicated test database name |
| `TEST_POSTGRES_USER` | None | Required local test role with `CREATEDB` |
| `TEST_POSTGRES_PASSWORD` | None | Required local test role password; keep private and out of Git |

SQLite remains the default local database and the basic setup above requires no
PostgreSQL server. To use PostgreSQL, explicitly set
`DATABASE_ENGINE=postgresql` and configure `POSTGRES_DB`, `POSTGRES_USER`,
`POSTGRES_PASSWORD`, `POSTGRES_HOST`, and `POSTGRES_PORT`. Configure
`POSTGRES_TEST_DB` to a different database name for the default settings.
For managed PostgreSQL, set `DATABASE_URL` to a `postgresql://` or
`postgres://` URL. URL-encode special characters in its username and password.
`DATABASE_URL` takes precedence over the individual connection settings;
`POSTGRES_SSLMODE` and `POSTGRES_SSLROOTCERT`, when explicitly set, override
the corresponding URL query options. Remote production connections require
`sslmode=verify-full`. PostgreSQL connections use a finite 10-second timeout
by default; `POSTGRES_CONNECT_TIMEOUT` overrides the URL query value, and a
URL `connect_timeout` is used when that variable is unset. Both accept integer
values from 1 to 60 seconds. For a persistent Render Django
service using Supabase PostgreSQL, prefer the Supabase Session Pooler and
confirm that its endpoint is reachable from Render before deployment; do not
assume transaction pooling.
Automated tests must instead use
`--settings=config.settings_test`, which reads only the required
`TEST_POSTGRES_*` connection values and permits only an unambiguous loopback
destination. Host overrides, libpq service routing, and remote routing
environment variables are rejected. Each test run may create and destroy its
dedicated local test database, so separate runs must not use the same test
database concurrently.

`config.settings` registers a loopback-only test runner
(`config.runners.LoopbackOnlyDiscoverRunner`). When tests are launched with the
default settings module, Django refuses to create or destroy test databases
unless every non-SQLite database host is `localhost`, `127.0.0.1`, or `::1`.
Remote hosts (including managed Supabase endpoints) fail closed with a generic
configuration error that directs you to `--settings=config.settings_test`.
There is no environment-variable bypass. Non-test commands (`migrate`,
`check`, `runserver`) are unaffected.

### Configure the local test database on Windows

Install PostgreSQL locally if it is not already installed, and start its
service. For the PostgreSQL 18 installation used by this workspace, open a
PowerShell session and connect as a local PostgreSQL administrator:

```powershell
& 'C:\Program Files\PostgreSQL\18\bin\psql.exe' `
  --host=127.0.0.1 --port=5432 --username=postgres --dbname=postgres
```

At the `psql` prompt, create a non-superuser test role with permission to let
Django create and remove its test database. Enter its password using psql's
hidden prompt:

```sql
CREATE ROLE curator_test LOGIN CREATEDB;
\password curator_test
\q
```

If that role already exists, use
`ALTER ROLE curator_test LOGIN CREATEDB;` instead of `CREATE ROLE`. Django
creates `curator_forum_test` itself; do not manually create or drop that
database. Set the test connection values in the ignored local `.env` file or
in the current PowerShell process. To set the password without echoing it in
PowerShell:

```powershell
$env:TEST_POSTGRES_HOST = '127.0.0.1'
$env:TEST_POSTGRES_PORT = '5432'
$env:TEST_POSTGRES_DB = 'curator_forum_test'
$env:TEST_POSTGRES_USER = 'curator_test'
$securePassword = Read-Host 'Local curator_test password' -AsSecureString
$passwordPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($securePassword)
try {
    $env:TEST_POSTGRES_PASSWORD = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($passwordPointer)
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($passwordPointer)
    $securePassword.Dispose()
}
```

Then run the check and test commands above in that same PowerShell session.
Use only a password created for the local test role; never copy Supabase
credentials into `TEST_POSTGRES_*`.

Remote PostgreSQL connections default to `sslmode=verify-full`. For a private
or self-managed server, provide the trusted CA certificate path with
`POSTGRES_SSLROOTCERT`; psycopg uses it for certificate validation. Loopback
hosts (`localhost`, `127.0.0.1`, and `::1`) do not require certificate
verification by default. When `DJANGO_DEBUG=False`, remote PostgreSQL requires
full hostname and certificate verification; weaker modes are rejected.

The console email backend is for local development only and prints
verification messages, including token-bearing links, to console output.
When `DJANGO_DEBUG=False`, set `EMAIL_BACKEND` to a non-console backend such as
`django.core.mail.backends.smtp.EmailBackend` and configure its delivery
settings. Startup rejects the console backend in production mode.

CoR documents use a private filesystem storage root that cannot generate
public URLs. In production (`DJANGO_DEBUG=False`), explicitly configure
`PRIVATE_COR_STORAGE_ROOT`; it must point to a persistent directory outside
the repository and every web-server document root, served directory, and
public alias. Do not configure Nginx, Apache, a CDN, or another web server to
serve or alias this directory. Relative paths resolve against the project
root. The default development path is a sibling directory outside the
repository. Built-in path checks cannot discover every external web-server
alias or deployment-specific mapping; production deployment must explicitly
verify that the configured storage root is not publicly served.

The storage backend requests directory mode `0700` and file mode `0600` when
Django creates new directories and files. On Linux/POSIX deployments, the
private root should have permissions equivalent to `0700` and stored files
permissions equivalent to `0600`. These creation modes do not secure a root
directory that already exists; check and secure existing directories during
deployment. The application does not recursively change permissions.

On Windows, apply restrictive Windows ACLs so only the application identity
and explicitly authorized system administrators can access the storage
directory. POSIX permission bits do not enforce Windows ACLs. The application
does not provide complete cross-platform permission or ACL enforcement.

Upload validation accepts `.pdf` files up to 6 MiB and uses pypdf to parse the
PDF structure. Filenames stored by the backend use random UUIDs rather than
the uploaded filename. Structural parsing is not malware detection or a
guarantee that a document is safe to open.

The reusable `apps.servers.storage.delete_cor()` service returns
`ALREADY_ABSENT` only when absence is confirmed. An inaccessible path,
filesystem error, or ambiguous state raises `CorDeletionError`; the exception
is chained for diagnostics while log messages omit the filename and underlying
exception text. The `apps.servers.services.cor_cleanup.attempt_cor_cleanup()`
service applies this behavior to approved/rejected `ServerRequest` and
`JoinRequest` rows. It re-reads current state, clears only the exact key that
was verified absent, and leaves failed cleanup retryable with attempt metadata.
The cleanup attempt is durably reserved as `processing` before storage; fresh
claims block other workers. Claims older than 30 minutes are considered
abandoned and may be recovered on the next cleanup run. The timeout assumes
storage work finishes within that interval; a worker that runs longer may
overlap recovery, though stale completion writes are fenced by the attempt
number and deletion is idempotent. The counter records reservations, not
guaranteed physical deletion calls: a process crash after reservation but
before storage can leave a reservation without a storage call.
Model saves reject replacing or clearing a decided request's CoR key. Direct
`QuerySet.update()`, bulk operations, raw SQL, and shell mutation bypass this
guard and are unsupported for decided-key changes.
Decision handlers mark cleanup pending with the final decision in their
existing database transaction and invoke the service with `transaction.on_commit`.

Retry pending cleanup manually with:

```powershell
python manage.py cleanup_pending_cor_files
python manage.py cleanup_pending_cor_files --limit 100
python manage.py cleanup_pending_cor_files --dry-run
```

`--limit` applies globally across both request models and the command selects
them fairly in deterministic round-robin order. Dry-run prints aggregate
eligible counts and explicitly does not check individual file existence. A
nonzero command result means a processed storage, retrieval, or persistence
failure requires attention; output does not claim pending state unless that
state was successfully confirmed.
Recurring retries are not automatic; run the command operationally or schedule
it externally and monitor its exit status. Legacy approved/rejected rows are
backfilled by the cleanup lifecycle migration: rows with a file key become
pending and rows without one become complete without accessing storage.

Registration links expire after 24 hours and can be used once. Opening a link
does not create an account; the email owner sets the password and records
consent on the linked form. Expired requests can be restarted without leaving
an email address permanently reserved. User passwords are stored using
Django's password hashing. Login sessions last 14 days.
The application redacts verification tokens from its configured Django
console and admin-email logs. Django development-server access logs and
external infrastructure logs may still record the original request URL;
configure those logs separately if token-bearing paths must be excluded. The
initial verification response uses a no-referrer policy, and subsequent forms
use tokenless URLs.

When `DJANGO_DEBUG=False`, Django redirects HTTP to HTTPS and enables secure
session/CSRF cookies and HSTS; configure the deployment proxy and allowed hosts
to preserve the original HTTPS scheme correctly.

The account authorization foundation separates verified authentication from
future resource authorization. Django staff/superuser access is for platform
administration. Future President/Officer access must be checked against each
server membership, not stored as a global User role.

## Project layout

- `config/` — Django settings and entry points
- `apps/` — feature apps
- `core/` — shared views and project-level functionality
- `templates/` — shared and app templates
- `static/` — CSS, JavaScript, and images

## Documentation

| Document | Description |
|---|---|
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | Technical deployment guide for Render + Supabase: environment variables, database, SMTP, static files, deployment procedure, verification. |
| [`docs/ADMIN_GUIDE.md`](docs/ADMIN_GUIDE.md) | Platform administrator manual: admin access, server request approvals, account deactivation/restoration, audit log inspection. |
| [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) | Student and class officer guide: account registration, CoR-backed server creation and join requests, channel navigation, anonymous posting, announcement tags, calendar, troubleshooting. |
| [`docs/production-deployment-runbook.md`](docs/production-deployment-runbook.md) | Issue #50 operational runbook: existing-service audit, CoR storage audit, migrations, email on Free Render, backups, smoke-test acceptance gate. |
| [`docs/production-smoke-test-record.md`](docs/production-smoke-test-record.md) | Issue #50 smoke-test evidence template for post-deploy verification. |
| [`docs/cor-storage-operations.md`](docs/cor-storage-operations.md) | CoR storage contract, backend configuration, private bucket requirements, legacy-reference audit. |
| [`docs/database-schema.md`](docs/database-schema.md) | Implemented and planned database entities and cardinality. |
| [`docs/issue-54-audit-report.md`](docs/issue-54-audit-report.md) | Issue #54 production CoR storage security and deletion compliance audit report. |
| [`docs/sprint4-staging-runbook.md`](docs/sprint4-staging-runbook.md) | Sprint 4 staging residual checklist and Supabase CA certificate procedure. |


## Development status

Sprint 1 account functionality includes institutional registration, consent
recording, email verification, email/password login, logout, a protected
dashboard, and Django admin support for the custom email-based User model.

Sprint 2 adds the server lifecycle and CoR-based membership workflows:
class server creation requests with CoR upload, join requests with CoR and
subject confirmation, President join-request review with mandatory rejection
reason, CoR deletion after approval/rejection, server membership roles
(Student/Officer/President), member list, role change, presidency transfer,
and server deletion by Platform Admin. Channels, discussions, announcements,
moderation, and notifications are implemented as described in the Routes
section above.

Still not implemented: password reset, two-factor authentication, social
login, calendar event editing or scheduling (calendar is read-only),
dedicated server browsing/discovery page (active servers are selectable via `/servers/join/`),
public channels, and a global President/Officer role (roles are server-scoped only).
