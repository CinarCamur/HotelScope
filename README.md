# HotelScope

This milestone runs a React connection status page, FastAPI and PostgreSQL 17 locally. No external API keys or guest data are needed. The [project brief](PROJECT.md) describes the planned features. The repository's root `index.html` is the separate project website.

## Prerequisites

Use Docker Desktop with Linux containers on Windows or macOS (Intel or Apple Silicon). Use Docker Engine **25.0+** for the [health check start interval](https://docs.docker.com/reference/dockerfile/#healthcheck) and Docker Compose **2.20.2+**. Check with `docker version` and `docker compose version`. No host Python, Node.js or database installation is needed.

Run the commands below from the repository root. Use a dedicated local database and volume per developer.

## Configure once

**Existing installation?** Read [Existing volumes](#existing-volumes) first. Keep any existing `.env` and add only missing settings.

For a new checkout, create the ignored `.env` file from [.env.example](.env.example).

**PowerShell**

```powershell
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

**macOS**

```sh
cp -n .env.example .env
chmod 600 .env
```

Use a password manager to generate **three different random passwords** (for example, 32 random alphanumeric characters each). Fill the blank values in `.env` before starting any container. Use single quotes around values with Compose interpolation characters such as `$`. Keep the file private, back it up securely and avoid exporting conflicting shell variables. Use `docker compose config --quiet` for validation since the full configuration can display secrets.

| Setting | Purpose |
| --- | --- |
| `POSTGRES_USER`, `POSTGRES_DB` | Initial administrator and database names. Both default to `hotelscope`. |
| `POSTGRES_PASSWORD` | Administrator password used by PostgreSQL and the setup job. |
| `APP_PASSWORD` | Login for `hotelscope_app`, used by FastAPI. |
| `MIGRATION_PASSWORD` | Login for `hotelscope_migrator`, used by Alembic. |
| `FRONTEND_PORT`, `BACKEND_PORT` | Optional host ports, defaulting to 5173 and 8000. Change these if a port is busy. |

## Start

```sh
docker compose up --build
```

Open [HotelScope](http://localhost:5173). Vite starts independently and retries an unavailable API during initial startup. A successful `provision` container exits with code 0. FastAPI starts after it succeeds. Both services should then show **Connected**. Select **Refresh** to check immediately or wait for the next 15-second check.

| Address | Purpose |
| --- | --- |
| [localhost:5173/api/health](http://localhost:5173/api/health) | Browser request through Vite |
| [localhost:8000/health](http://localhost:8000/health) | Direct API status |
| [localhost:8000/docs](http://localhost:8000/docs) | Interactive API documentation |

Web ports bind to loopback. PostgreSQL is only available inside Compose at `db:5432`. A successful `SELECT 1` returns HTTP 200. Database failure returns HTTP 503 with `{"backend":"ok","database":"unavailable"}`. If the API is unreachable the page reports the database as **Unknown**.

Press Ctrl+C to stop the foreground stack or run `docker compose stop` in another terminal. The named `postgres_data` volume persists across stops and container recreation. Never use `down -v` to troubleshoot a connection failure.

## Existing volumes

Keep the original Compose project name, administrator, database name and any developer-defined passwords. A renamed directory can select a different volume. Check `docker volume ls` and use the original `COMPOSE_PROJECT_NAME` when necessary. Back up valuable data before a privilege change.

- **Existing private admin password** — keep it in `POSTGRES_PASSWORD`. Fill in missing application and migration passwords. If those roles already exist, supply their current passwords.
- **Old scaffold using the shared default** — choose a new private admin password in `.env`. Changing the file alone cannot rotate a password on an initialized volume. Start only the database with `docker compose up -d db`. On the original local image, run `docker compose exec db psql -U hotelscope -d hotelscope` using the original names. Enter `\password` at the psql prompt, enter the new admin password twice at the hidden prompts, then enter `\q`. Only do this for the old shared default. If local authentication fails, recover the original admin access before continuing.
- **Already upgraded** — reuse the same `.env`. The setup job checks existing logins and stops on mismatches. Restore matching settings instead of resetting the volume.

Run the normal startup command after configuration. Setup creates missing restricted roles in a transaction, removes public temporary-table and public-schema creation privileges, and transfers an admin-owned `public.alembic_version` to the migrator. Other tables and rows are left in place. Review privileges and ownership separately before using any database shared with other applications.

## Development and checks

Edit source files on the host. Vite and Uvicorn poll read-only mounts for changes in `frontend/src` and `backend/app`. The frontend HTML, Vite, TypeScript and shadcn configuration, plus both test directories, are mounted too. Restart the relevant service after configuration changes if the tool does not reload them. Rebuild with `docker compose up --build` after changing dependencies, Dockerfiles or setup code. Recreate services with `docker compose up -d` after changing port settings. Use `docker compose logs provision backend db frontend` to diagnose startup issues.

Run checks in a second terminal while the stack is running.

```sh
docker compose --profile tools config --quiet
docker compose ps -a
docker compose exec frontend npm test
docker compose exec frontend npm run build
docker compose exec backend python -m unittest discover -s tests -v
docker compose exec backend pip check
```

The frontend tests use Node's built-in test runner. Backend tests need the local database and include a deliberately slow query that PostgreSQL cancels. The probe allows 0.5 seconds for pool checkout, 2 seconds to connect, 1 second per statement and 4 seconds overall. Docker's HTTP client waits 5 seconds. The browser deadline is 6 seconds.

### Migrations

Use the separate `migrate` service while the stack is running. Build it on first use and after backend dependency changes. Application startup does not apply schema migrations automatically.

```sh
docker compose build migrate
docker compose run --rm --no-deps migrate upgrade head
docker compose run --rm --no-deps migrate check
```

There are no business tables yet. The migration role can create objects in the public schema. The runtime role has connection and schema usage privileges. Future migrations must grant `hotelscope_app` only the table and sequence access they need. Keep migration metadata private to the migrator and administrator.

Import new models in `backend/alembic/env.py` so they appear in `Base.metadata`. Run `docker compose run --rm --no-deps migrate revision --autogenerate -m "describe change"`. Review the generated file in `backend/alembic/versions` before upgrading, especially any proposed removals. The migration directory is writable by this service.

### Dependencies

The frontend uses `npm ci` with `package-lock.json`. Keep direct Python dependencies in `backend/requirements.txt` and the full resolved Linux Python 3.13 environment in `backend/requirements.lock`. To refresh the lock after editing direct requirements, run this in PowerShell or macOS. It resolves dependencies in a clean disposable virtual environment and writes the lock using the container shell.

```sh
docker compose run --rm --no-deps -v "${PWD}/backend:/work" backend sh -ec 'python -m venv /tmp/lock && /tmp/lock/bin/pip install -r /work/requirements.txt && /tmp/lock/bin/pip freeze > /work/requirements.lock'
```

Review the resolved versions, rebuild the stack and migration image, then rerun the checks on supported architectures.

See [architecture](ARCHITECTURE.md) and [contributor instructions](AGENTS.md) for the shared project conventions.
