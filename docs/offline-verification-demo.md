# Offline Verification Demo

This demo uses the repository's existing Django email-verification and CoR
workflows. It does not use public media storage or external email delivery.

## Prerequisites

- Docker Desktop with Compose
- Python virtual environment for the repository
- PostgreSQL and Mailpit ports `5433`, `1025`, and `8025` available locally

## Configuration

Create both of these files from `.env.demo.example`, using the same database
values in each copy:

- repository-root `.env.demo` for Docker Compose
- `%LOCALAPPDATA%\CuratorClassForum\Demo\.env.demo` for `config.settings_demo`

Set `PRIVATE_COR_STORAGE_ROOT` to a private local directory. Keep
`EMAIL_HOST=127.0.0.1` and `EMAIL_PORT=1025`.

The demo retains the institutional email-domain rule. Use an address ending in
`iskolarngbayan.pup.edu.ph` unless the demo environment explicitly overrides
`INSTITUTIONAL_EMAIL_DOMAIN`.

## Start

From the repository root:

```powershell
docker compose --env-file .env.demo up -d db mailpit
```

Activate the virtual environment, then start Django:

```powershell
Remove-Item Env:DATABASE_URL,Env:DATABASE_ENGINE,Env:POSTGRES_DB,Env:POSTGRES_USER,Env:POSTGRES_PASSWORD,Env:POSTGRES_HOST,Env:POSTGRES_PORT -ErrorAction SilentlyContinue
python manage.py migrate --settings=config.settings_demo
python manage.py runserver 127.0.0.1:8000 --settings=config.settings_demo
```

Open:

- Application: `http://127.0.0.1:8000`
- Mailpit: `http://127.0.0.1:8025`

## Email verification

Register using an institutional demonstration address, then open Mailpit and
follow the verification link in the received message. Confirm the account is
blocked before verification and can log in after verification.

## CoR verification

Use the normal student, Admin, and President interfaces. Upload a valid PDF
and demonstrate the intended pending review, approve/reject decision,
membership or server result, subject access, and post-decision CoR
inaccessibility. CoR files remain in the configured private filesystem root,
not a public media directory.

For server creation, use the Admin review workflow. For joining an existing
server, use that server's President review workflow.

## Stop

```powershell
docker compose --env-file .env.demo down
```
