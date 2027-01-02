# HotelScope

HotelScope includes React sign-in, a sample dashboard, a connection status page, FastAPI health endpoint, PostgreSQL 17, [database v1.4](docs/DATABASE.md) and internal services for [manual intake](docs/BUSINESS_LOGIC.md#intake-and-replay), [classification, ownership and scoped queues](docs/BUSINESS_LOGIC.md#complaint-work-and-queues). The backend also implements [lifecycle commands](docs/BUSINESS_LOGIC.md#complaint-lifecycle), [SLA evaluation](docs/SLA.md#reading-results), [internal notes and mentions](docs/BUSINESS_LOGIC.md#internal-notes) and the [in-app inbox](docs/NOTIFICATIONS.md#inbox). Milestone 3.9B includes [mock analysis, comparison and evaluation](docs/ANALYSIS.md). Milestone 3.9C adds [manager reports](docs/REPORTING.md). These are internal Python services. HTTP business routes, workflow screens and live AI integration remain planned. No external API keys or guest data are needed. The [project brief](PROJECT.md) describes the planned features. The repository's root `index.html` is the separate project website.

**Milestone 4.3 adds [internal credential verification](docs/AUTHENTICATION.md#internal-credential-service).** Rebuild the backend image for the pinned Argon2id dependencies. Verification requires released v1.4 and the existing auth secret. Health checks do not invoke it or upgrade a database. See [upgrade to v1.4](#upgrade-to-v14) for the two new provisioning secrets, staged grants and unfiltered Alembic check.

**Milestone 4.4A adds [persistent session database functions](docs/AUTHENTICATION.md#session-database-interface).** The session revision keeps the v1.4 tables and ORM intact. Rebuild provision and migrate before a planned upgrade. Pulling this change requires no immediate database change.

**Milestone 4.4B adds [internal session services](docs/AUTHENTICATION.md#internal-session-service).** Use the [disposable tests](docs/INTEGRITY_TESTS.md#session-checks) to exercise them against the released head. There are no new dependencies, settings or migrations. Leave development at its installed revision.

**Milestone 4.5A adds [HTTP authentication](docs/AUTHENTICATION.md#http-contract).** With the [released head](#verify-and-resume) and the restricted auth password, explicitly set `AUTH_PROFILE=loopback` and `AUTH_ORIGIN=http://localhost:5173` in private development configuration to enable the original four endpoints on a private machine. Match the actual frontend port and hostname. Rebuild and recreate the backend and frontend when ready to apply the server and proxy settings. Without an origin the default production profile keeps authentication unavailable. Read [deployment and limits](docs/AUTHENTICATION.md#deployment-and-limits) before configuring another origin. No new dependencies, grants, migrations or seeded accounts. Use [isolated HTTP tests](docs/INTEGRITY_TESTS.md#http-checks) for verification. The sign-in screen uses the same origin for login, session restoration and current-device logout.

**Milestone 4.5A.1** tightens the [browser contract](docs/AUTHENTICATION.md#http-contract). Omit explicit default ports (`:80` for HTTP and `:443` for HTTPS) from `AUTH_ORIGIN`. Use the exact endpoint paths without trailing slashes and send no body with GET me. The existing loopback example needs no changes. No migration or new dependency is required.

**Milestone 4.5B** connects internal services to [persistent sessions](docs/AUTHENTICATION.md#business-transaction-authorization). Pass the identity from login or passive lookup to the service. Hotel access is checked separately on each call. No business HTTP routes, settings, grants, migrations or dependency changes. See the [authenticated business tests](docs/INTEGRITY_TESTS.md#authenticated-business-checks).

**Milestone 4.5C** adds [authenticated password change](docs/AUTHENTICATION.md#authenticated-password-change). The fifth endpoint's database function arrived in `e2a19d3b745c`. See [upgrade to v1.4](#upgrade-to-v14) before enabling it. No new dependencies or configuration. Changing a password signs the account out on every device.

**Milestone 4.6A** adds [operator commands, private delivery and receipts](docs/AUTHENTICATION.md#trusted-account-operations) and [employee activation and reset](docs/AUTHENTICATION.md#activation-and-reset-requests). The code functions arrived in `f46a7c31b902`. No dependency or new secret is needed. An existing development installation at `d8b74f213ea6` stays there until a separately scheduled [upgrade](#upgrade-to-v14).

**Milestone 4.6B** adds [hotel administration, operator instructions and reviewed reinstatement](docs/AUTHENTICATION.md#hotel-and-account-administration).

**Milestone 4.6C.1** adds [credential replacement during suspension](docs/AUTHENTICATION.md#suspended-credential-replacement), serialized administrative events and a referral quota based on actual issuance. This checkout requires released `b71c49e60ad2`. Before resuming, reconcile [historical suspension evidence](docs/AUTHENTICATION.md#administrative-ordering) and reissue any needed referrals. Keep the previous backend paired with older installations until a scheduled upgrade. No new application dependency, port or secret is required.

## Prerequisites

Use Docker Desktop with Linux containers on Windows or macOS (Intel or Apple Silicon). Use Docker Engine **25.0+** for the [health check start interval](https://docs.docker.com/reference/dockerfile/#healthcheck) and Docker Compose **2.20.2+**. Check with `docker version` and `docker compose version`. No host Python, Node.js or database installation is needed.

Run the commands below from the repository root. Use a dedicated local database and volume per developer.

## Configure once

**Existing installation?** Read [Existing volumes](#existing-volumes) first. Keep any existing `.env` and add only missing settings. For an installed v1.2 database go directly to [the upgrade procedure](#upgrade-an-existing-v12-database) before starting the full stack.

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

Use a password manager to generate **five different random passwords** (for example, 32 random alphanumeric characters each). Fill the blank values in `.env` before starting any container. Use single quotes around values with Compose interpolation characters such as `$`. Keep the file private, back it up securely and avoid exporting conflicting shell variables. Use `docker compose config --quiet` for validation since the full configuration can display secrets.

| Setting | Purpose |
| --- | --- |
| `POSTGRES_USER`, `POSTGRES_DB` | Initial administrator and database names. Both default to `hotelscope`. |
| `POSTGRES_PASSWORD` | Administrator password used by PostgreSQL and the setup job. |
| `APP_PASSWORD` | Login for `hotelscope_app`, used by FastAPI. |
| `MIGRATION_PASSWORD` | Login for `hotelscope_migrator`, used by Alembic. |
| `AUTH_PASSWORD`, `OPERATOR_PASSWORD` | Separate restricted `hotelscope_auth` and `hotelscope_operator` logins. Setup receives both. The backend also receives `AUTH_PASSWORD` for the separate credential engine. Keep the operator secret out of runtime services. |
| `FRONTEND_PORT`, `BACKEND_PORT` | Optional host ports, defaulting to 5173 and 8000. Change these if a port is busy. |

## Start

```sh
docker compose up --build
```

Open [HotelScope](http://localhost:5173) to sign in and see eligible hotels. The [dashboard preview](http://localhost:5173/preview) is available only on the Vite development server. It uses a fixed synthetic week without an account. Production builds omit the preview, its link and sample data. Added sample reviews stay in memory until reload. Use fictional text only. Rebuild the frontend image after pulling to install the bundled Inter font.

Open [System status](http://localhost:5173/status) for connection checks. Vite starts independently and retries an unavailable API during initial startup. A successful `provision` container exits with code 0. FastAPI starts after it succeeds. Both services should then show **Connected**. Select **Refresh** to check immediately or wait for the next 15-second check.

| Address | Purpose |
| --- | --- |
| [localhost:5173/api/health](http://localhost:5173/api/health) | Browser request through Vite |
| [localhost:8000/health](http://localhost:8000/health) | Direct API status |
| [localhost:8000/docs](http://localhost:8000/docs) | Interactive API documentation |

Web ports bind to loopback. PostgreSQL is only available inside Compose at `db:5432`. A successful `SELECT 1` returns HTTP 200. Database failure returns HTTP 503 with `{"backend":"ok","database":"unavailable"}`. If the API is unreachable the page reports the database as **Unknown**.

**Connected** confirms database connectivity only. An empty database also passes the health check. After provisioning succeeds, [install or upgrade the schema](#migrations) in a second terminal, including on an existing Milestone 1 volume.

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

The frontend suite uses Node's built-in test runner for [health checks](frontend/tests/health.test.mjs), [authentication requests](frontend/tests/auth.test.mjs), [session ordering](frontend/tests/session.test.mjs) and [production preview exclusion](frontend/tests/preview.test.mjs). Only the health checks count toward the [integrity inventory](docs/INTEGRITY_TESTS.md#automated-inventory).

Backend tests need the local database and include a deliberately slow query that PostgreSQL cancels. The probe allows 0.5 seconds for pool checkout, 2 seconds to connect, 1 second per statement and 4 seconds overall. Docker's HTTP client waits 5 seconds. The browser health check deadline is 6 seconds.

Ordinary backend discovery runs health and offline tests and skips the isolated database classes. Follow [Isolated database integrity tests](docs/INTEGRITY_TESTS.md) for the full suite and separate opt-in migration regressions. Run that Compose file separately from the development stack.

For the Milestone 3.9D service walkthrough, see the [synthetic demonstration](docs/DEMO.md) and [acceptance matrix](docs/ACCEPTANCE_TESTS.md).

### Migrations

The repository chain is `base → a137d82f0c49` (Milestone 2, v1.2) `→ b83c29e41f06` (v1.3) `→ c47f1a9e62bd` (v1.4) `→ d8b74f213ea6` (session functions) `→ e2a19d3b745c` (password change) `→ f46a7c31b902` (account codes) `→ ab62d509fc81` (administration) `→ b71c49e60ad2` (lifecycle, head). Pulling code and starting services leave each developer's installed revision unchanged. Use `current` to check it. The commands below work from the repository root in PowerShell and macOS shells. Stop at any failure.

#### Fresh installation

Complete [Start](#start) and wait for provisioning. For an empty Milestone 1 database first follow [Existing volumes](#existing-volumes). Build the migration image on first use and after dependency changes.

```sh
docker compose build migrate
docker compose run --rm --no-deps migrate current
```

An empty database initially reports no revision. If it already has v1.2, follow the upgrade procedure below. For a fresh installation run the following command and continue with [upgrade to v1.4](#upgrade-to-v14). The first revision installs 17 tables, four roles and seven sources including `IN_PERSON`. No revision creates hotel or guest data. Stop at v1.3 before preparing the extra roles. Do not run an unprepared upgrade to head.

```sh
docker compose run --rm --no-deps migrate upgrade b83c29e41f06
```

#### Upgrade an existing v1.2 database

Use the original project, volume and credentials. First run the [disposable tests](docs/INTEGRITY_TESTS.md) on the intended PostgreSQL 17 image. Schedule a maintenance window. Stop imports, workers and other writers, close open database transactions and keep the database running. The migration takes exclusive table locks and rewrites data. Allow disk space for the rewrites and backup.

```sh
docker compose stop backend
docker compose up -d --wait db
docker compose build provision migrate operator
docker compose run --rm --no-deps migrate current
```

Wait for a healthy database. Confirm `a137d82f0c49` and the intended volume before proceeding. If already at the target, skip the upgrade. Investigate any other revision.

**Back up before changing privileges or schema.** Use a fresh filename for each backup. The commands assume the original PostgreSQL container's local administrator socket access. Keep the archive private, outside Git, with a separate secure copy of the matching configuration and credentials. Use Compose copy to preserve binary bytes on Windows.

```sh
docker compose exec -T db sh -ec 'export PGUSER=$POSTGRES_USER PGDATABASE=$POSTGRES_DB; umask 077; test ! -e /tmp/hs-v12.dump; pg_dump -Fc -f /tmp/hs-v12.dump; pg_restore -l /tmp/hs-v12.dump >/dev/null'
docker compose cp db:/tmp/hs-v12.dump ./hs-v12.dump
```

Verify the host archive by [restoring a separate copy](#restore-a-backup) before continuing. Keep writers stopped. Recheck role setup and apply only the intended revision.

```sh
docker compose run --rm --no-deps provision
docker compose run --rm --no-deps migrate upgrade b83c29e41f06
```

#### Upgrade to v1.4

For a fresh install or a just-upgraded v1.2 database continue here. For an existing v1.3 volume keep the same project, original credentials and database. Add independent private `AUTH_PASSWORD` and `OPERATOR_PASSWORD` settings. Confirm the intended volume, stop all writers, drain sessions and keep only the database running. **Before prepare on any populated v1.3 installation**, complete the [v1.3 backup and recovery rehearsal](#logical-recovery-for-v13-and-v14). Keep the source offline throughout.

Run these commands individually in PowerShell or macOS from the repository root. Stop on error. For existing `c47f1a9e62bd`, `d8b74f213ea6`, `e2a19d3b745c`, `f46a7c31b902` or `ab62d509fc81` installations follow the same writer exclusion, backup, rehearsal and image rebuild precautions. If already at `b71c49e60ad2`, verify or retry an interrupted release.

```sh
docker compose stop backend
docker compose up -d --wait db
docker compose build provision migrate operator
docker compose --profile tools config --quiet
docker compose run --rm --no-deps migrate current
```

Choose the prerequisite that matches the verified revision and phase.

- At `b83c29e41f06` run `docker compose run --rm --no-deps provision python provision.py prepare`.
- At released `c47f1a9e62bd`, `d8b74f213ea6`, `e2a19d3b745c`, `f46a7c31b902` or `ab62d509fc81` run `docker compose run --rm --no-deps provision python provision.py verify`. Skip prepare.
- At a known staged v1.4 revision keep writers stopped and proceed directly to upgrade. Stop on an unknown phase.

Apply the migration and confirm release before [verification](#verify-and-resume).

```sh
docker compose run --rm --no-deps migrate upgrade b71c49e60ad2
docker compose run --rm --no-deps provision python provision.py release
```

Prepare validates the parent and provisions only logins and CONNECT. The upgrade from v1.3 passes through `c47f1a9e62bd` and commits staged with no runtime function execution. When upgrading a released v1.4 database, the migrator validates the existing release and grants the [additional function permissions](docs/DATABASE.md#session-database-infrastructure) in the same transaction as the corresponding revision. Release applies function execution and schema USAGE together. The setup administrator must be able to manage roles, act as the migrator and grant schema usage. Repeated normal provisioning at v1.4 verifies the released state. It will fail closed on staged or inconsistent grants.

All four explicit phases require five nonempty, distinct passwords. The setup job uses SCRAM-SHA-256 connections to check the configured administrator and each existing login against the intended database, including the application and migrator. Only prepare may create missing auth and operator logins. Existing passwords are never reset. A failed check aborts the transaction. Restore matching settings before retrying.

#### Verify and resume

```sh
docker compose run --rm --no-deps migrate current
docker compose run --rm --no-deps migrate heads
docker compose run --rm --no-deps migrate check
docker compose run --rm --no-deps provision python provision.py verify
```

Expect `b71c49e60ad2 (head)` and successful privilege verification. See the [installed inventory](docs/DATABASE.md#session-database-infrastructure). `migrate check` must report `No new upgrade operations detected.` Stop on any difference. The [isolated checks](docs/INTEGRITY_TESTS.md#authentication-migration-tests) also compare checks, indexes, grants, routines and triggers. Compare important record counts and representative historical IDs, fingerprints and deadlines with the backup. Restart the backend with `docker compose up -d --build backend`, check `/health` and resume other writers only after successful verification.

On failure leave writers stopped, check `current` and investigate the error. A failed migration leaves its preceding committed revision. At v1.3, inspect grants and retry prepare and upgrade. If still at `c47f1a9e62bd`, `d8b74f213ea6`, `e2a19d3b745c`, `f46a7c31b902` or `ab62d509fc81`, check the archived phase and retry the upgrade after resolving the cause. At staged head, retry release with the original secrets. Prepared cluster logins survive migration failures. Follow the [guarded recovery rules](docs/AUTHENTICATION.md#migration-and-recovery). Resolve drift before retrying. Never stamp past a failed guard. A v1.3 downgrade is restricted to compatible seed-only disposable databases. The initial downgrade deletes application tables. Use forward repair or separately approved recovery for populated databases.

#### Restore a backup

For **v1.3 and v1.4** use [logical recovery](#logical-recovery-for-v13-and-v14) below. The following older example is for v1.2 only. With the original cluster and provisioned roles available, restore into a **new database**. Choose unused names for the database and incoming archive. Never point this procedure at an existing destination. Stop immediately if database creation fails. The archive includes object ownership and grants. Cluster logins and passwords are separate.

```sh
docker compose cp ./hs-v12.dump db:/tmp/hs-restore.dump
docker compose exec -T db sh -ec 'export PGUSER=$POSTGRES_USER; createdb -T template0 hs_restore; pg_restore --exit-on-error --single-transaction -d hs_restore /tmp/hs-restore.dump'
docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore provision
docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore migrate current
```

Confirm the archived revision (`a137d82f0c49` here), ownership, grants and expected data in the copy. A rehearsal leaves the configured database unchanged. For actual recovery, keep writers stopped, retain the original database and switch `POSTGRES_DB` in the private configuration only after approval. Use matching application code or upgrade the verified copy before resuming. Securely retire temporary archives and rehearsal copies when no longer needed.

#### Logical recovery for v1.3 and v1.4

These commands work from the repository root in PowerShell and macOS shells. Run each separately and stop at the first failure. Use only a trusted archive. Keep the configured source, its administrator and restricted cluster logins available. This procedure rehearses a separate database on that cluster. It does not rebuild a lost cluster or recover missing role passwords.

1. Stop backend, imports, workers and all other clients. Confirm the project, volume, destination names, original private credentials and PostgreSQL 17 build. Keep the database running. Use a private host directory outside version control for the archive. The example uses the parent directory. Choose unused filenames and a fresh database name each time, using lowercase ASCII letters, digits and underscores. Record the source revision, release phase and historical row counts, identifiers and timestamps for comparison.

```sh
docker compose stop backend
docker compose up -d --wait db
docker compose build provision migrate operator
docker compose --profile tools config --quiet
docker compose run --rm --no-deps migrate current
docker compose cp backend/archive.sh db:/tmp/archive.sh
```

For a released v1.4 source also run `docker compose run --rm --no-deps provision python provision.py verify`. For a known interrupted installation record the staged phase. Investigate unknown or partial grants before proceeding.

2. [archive.sh](backend/archive.sh) uses the database container's PostgreSQL tools. The backup is a custom-format dump. Compose copy preserves binary bytes in PowerShell. For a rehearsal, transfer the archive out and back. For actual recovery use the previously secured archive as the incoming file.

```sh
docker compose exec -T db sh /tmp/archive.sh backup hs_backup
docker compose cp db:/tmp/hs_backup.dump ../hs_backup.dump
docker compose cp ../hs_backup.dump db:/tmp/hs_incoming.dump
```

3. Choose **one** path below. Restore creates a new database from template0, revokes all PUBLIC database privileges before loading any rows, and runs pg_restore in one transaction with ownership and grants intact. A failed creation stops before restore. A failed load leaves the destination isolated. Never reuse a failed destination. Keep the original configuration pointed at the source for the recover command. The administrator must own the idle destination. The recovery job checks cluster logins against the configured database while the target is closed, then verifies the target as migrator before committing direct CONNECT grants. No PUBLIC CONNECT or TEMP is needed.

**Populated v1.3** (`b83c29e41f06`). Recovery includes prepare. Repeat prepare against the copy to check the actual login paths before upgrading it.

```sh
docker compose exec -T db sh /tmp/archive.sh restore hs_incoming hs_restore_v13
docker compose run --rm --no-deps provision python provision.py recover hs_restore_v13 v13
docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore_v13 provision python provision.py prepare
docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore_v13 migrate upgrade b71c49e60ad2
docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore_v13 provision python provision.py release
```

**Released v1.4** (`c47f1a9e62bd`, `d8b74f213ea6`, `e2a19d3b745c`, `f46a7c31b902`, `ab62d509fc81` or `b71c49e60ad2`). Replace `OPERATOR_UUID` with the verified recovery operator's non-secret UUID. Recovery invalidates every unrevoked session, outstanding code and unspent hotel referral and records [restore evidence](docs/AUTHENTICATION.md#restored-credentials) atomically. For a known staged archive replace `released` with `staged`, then explicitly run release on that copy before verification. Never use release to conceal unexpected grants.

```sh
docker compose exec -T db sh /tmp/archive.sh restore hs_incoming hs_restore_released
docker compose run --rm --no-deps provision python provision.py recover hs_restore_released released OPERATOR_UUID
```

For a historical `c47f1a9e62bd`, `d8b74f213ea6`, `e2a19d3b745c`, `f46a7c31b902` or `ab62d509fc81` archive, verify its recovered release with `docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore_released provision python provision.py verify`, then upgrade that isolated copy with `docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore_released migrate upgrade b71c49e60ad2` before the head checks.

4. Verify the copy. Substitute `hs_restore_v13` for `hs_restore_released` throughout when using the parent path.

```sh
docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore_released migrate current
docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore_released migrate heads
docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore_released migrate check
docker compose run --rm --no-deps -e POSTGRES_DB=hs_restore_released provision python provision.py verify
```

Require the single lifecycle head `b71c49e60ad2`, clean metadata comparison and successful role verification. Compare historical data with the recorded source baseline and reconcile intentional revocations and new evidence separately. A failed recovery transaction leaves the copy closed. Inspect the failure and retry with corrected credentials or phase only after checking the target. A completed recovery refuses a second invocation. Use verify for subsequent checks.

Keep all services stopped until later password changes, suspensions and membership restrictions have been reconciled. Require trusted account recovery wherever freshness cannot be established. A rehearsal never switches the configured database. Only after separate approval for an actual recovery may you switch the private database setting, repeat verification and resume service. Securely retire temporary archives and rehearsal copies once no longer required. See the [tested platform and regression scope](docs/INTEGRITY_TESTS.md#authentication-migration-tests).

#### Ownership and future revisions

The administrator provisions logins. `hotelscope_migrator` owns the migrated objects and maintains Alembic metadata. FastAPI uses `hotelscope_app` with [restricted table and column privileges](docs/DATABASE.md#dependency-order-and-grants). Lookups are read-only, history and feedback are append-only, and account reads exclude credentials. The application cannot administer the schema or physically delete records.

For future schema changes, register new models in `backend/app/models/__init__.py`. Alembic imports that package before reading `Base.metadata`. Run `docker compose run --rm --no-deps migrate revision --autogenerate -m "describe change"`. Review the generated file in `backend/alembic/versions` before upgrading, especially any proposed removals. The migration directory is writable by this service. Keep all three pre-session migrations and the separate [v1.4 privilege sequence](docs/AUTHENTICATION.md#migration-and-recovery) intact.

### Dependencies

The frontend uses `npm ci` with `package-lock.json`. Keep direct Python dependencies in `backend/requirements.txt` and the full resolved Linux Python 3.13 environment in `backend/requirements.lock`. To refresh the lock after editing direct requirements, run this in PowerShell or macOS. It resolves dependencies in a clean disposable virtual environment and writes the lock using the container shell.

```sh
docker compose run --rm --no-deps -v "${PWD}/backend:/work" backend sh -ec 'python -m venv /tmp/lock && /tmp/lock/bin/pip install -r /work/requirements.txt && /tmp/lock/bin/pip freeze > /work/requirements.lock'
```

Review the resolved versions, rebuild the stack and migration image, then rerun the checks on supported architectures.

See [architecture](ARCHITECTURE.md) and [contributor instructions](AGENTS.md) for the shared project conventions.
