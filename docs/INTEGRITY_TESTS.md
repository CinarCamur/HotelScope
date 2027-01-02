# Isolated database integrity tests

Use `backend` for complete discovery at the lifecycle head, `safeguards` and `history` for the historical revisions and the [authentication migration tests](#authentication-migration-tests) for the v1.4 transition. Do not combine these projects with development Compose.

Run from the repository root with Docker Compose. Choose **one** suite per fresh project.
Repeat the whole shell block with a new ID for each remaining suite.

| Suite | Execution and expected coverage |
| --- | --- |
| `backend` | Fresh upgrade through v1.2 and v1.3 to the released lifecycle head, Alembic check and all [discoverable tests](#automated-inventory), including [authenticated business checks](#authenticated-business-checks), two [review contract checks](../backend/tests/test_review_contracts.py), 37 [browser and HTTP checks](#http-checks), 37 [session service checks](#session-checks), 19 [session tests](../backend/tests/test_session_functions.py), 21 [credential checks](#credential-checks), seven [authentication ORM tests](../backend/tests/test_authentication_models.py), 11 [acceptance workflows](ACCEPTANCE_TESTS.md), 30 [reporting checks](#reporting-checks), 31 [analysis checks](#analysis-checks), 35 [discussion and inbox checks](#discussion-and-inbox-checks), 15 [clock](../backend/tests/test_sla.py), 33 [SLA service](../backend/tests/test_sla_services.py), 21 [historical evidence](../backend/tests/test_evidence.py), 29 [lifecycle integration](../backend/tests/test_lifecycle.py), six [lifecycle rule](../backend/tests/test_lifecycle_rules.py), 31 [database](../backend/tests/test_database_integrity.py), 16 [business access](../backend/tests/test_business_access.py), 24 [intake](../backend/tests/test_intake.py), 25 [complaint work](../backend/tests/test_work.py), six [intake request](../backend/tests/test_intake_requests.py) and five [work rule](../backend/tests/test_work_rules.py) tests |
| `safeguards` | Seven [opt-in tests](../backend/tests/migration_safeguards.py) including 64 drift rejections across the two revisions and a seed-only downgrade and reinstall |
| `history` | One [opt-in regression](../backend/tests/migration_history.py) covering a populated parent, failure, rollback, retry and populated downgrade refusal |

### Authentication migration tests

Use one fresh project per suite. The [v1.4 tests](../backend/tests/migration_v14.py) and [archive tests](../backend/tests/migration_recovery.py) require matching project markers and verified empty sources. Only safeguards, v14.*, sessions.* and recovery.* receive the disposable administrator secret in the test container.

| Suite | Required result |
| --- | --- |
| `v14.Fresh` | Missing prerequisites rejected. With PUBLIC schema usage removed, release interruption rolls back and retry succeeds. Verify ACL, membership, owner, function, dependency and trigger drift rejection. Even one denial event prevents reversal. |
| `v14.RoundTrip` | HS42C-R09. Use an explicitly administrator-owned public schema. Compare catalogs before and after seed-only detach and downgrade, historical reversal, reinstall and release. Execute offline SQL in both directions. |
| `v14.Populated` | HS42C-R07/R08/R10. Interrupt after trigger creation and again after the revision update, compare parent state and retry. Compare 88 rows in 19 tables, reproduce physical ORM DDL in a rollback-only schema, check real restricted connections, effective grants, functions, terminal boundaries and populated detach denial. |
| `v14.Credentials` | HS42C-R05/R06. Reject missing, empty, duplicate and stale settings. Compare state after each failure, interrupt login creation, retry all four phases and recheck release. |
| `sessions.Transition` | [Session and password-change migrations](../backend/tests/migration_sessions.py) staged offline upgrade, release, refusal before detach and exact seed-only offline reversal. |
| `sessions.Released` | Released populated v1.4, injected failure after revision update, rollback and retry, all table data, ACLs, drift, failed LOGIN audit and populated detach refusal. |
| `sessions.Lifecycle` | Upgrade released, populated administration with unresolved, resolved and ambiguous suspensions. Check rollback, retry, preservation, grant boundaries, re-review, rejection of a stale historical session and trigger drift. Transition also checks staged offline upgrade and guarded reversal. |
| `recovery.Lifecycle` | Restore head with a pending compromise, cancel its private grant and the hotel referral, retain the requirement and check actual referral capacity. |
| `sessions.Administration` | Interrupt a populated released code upgrade, compare rollback and retry, test actual privileges, drift and detach refusal. Transition also exercises offline staged installation, release and reversal of the administration revision. |
| `recovery.Administration` | Restore the administration archive under quarantine, verify sessions, codes, referral cancellation, evidence and the complete catalog. |
| `sessions.Codes` | Interrupt the released populated password-change upgrade, compare the rollback, retry, check data, restricted callers and detach denial. Transition also tests the staged lifecycle upgrade and offline reversal. |
| `recovery.Codes` | Restore a released lifecycle archive, verify both code purposes and all terminal states, audit and quarantine rollback, then check head. |
| `sessions.Change` | Released populated session parent, interrupted password-change migration, exact rollback, retry, preserved rows, restricted roles, routine drift and populated detach refusal. |
| `recovery.Change` | Restore a released password-change archive, invalidate outstanding credentials, verify the complete catalog and run the unfiltered head check. |
| `recovery.Sessions` | Restore a released session archive. Verify invalidation, evidence, failure rollback and catalog drift before upgrading to head. |
| `recovery.Staged` | Restore staged session revision, reject the wrong phase and require explicit release after invalidation. |
| `recovery.Parent` | HS42C-R01/R03/R11. Restore 90 historical rows including active, inactive and deleted accounts. Compare a reparsed pristine catalog, prepare, upgrade and release. Require preserved fields and null activation. |
| `recovery.Released` | HS42C-R02/R03/R04/R12. Restore a released archive. Exercise wrong phase and interrupted invalidation, compare all rows, cancel outstanding proofs, retain terminal evidence, check read-only validity and reject altered checks, indexes, grants, routines and triggers. |

The archive suites use [the same helper](../backend/archive.sh) as [developer recovery](../README.md#logical-recovery-for-v13-and-v14). Each creates a custom-format dump, transfers it through a private temporary file and restores to a separate template0 database inside its disposable cluster. The test then runs the recovery and verification functions against that copy. The source schema reparse is rolled back. The historical suites verify the restored catalog and mapped metadata before upgrading to head for the unfiltered Alembic check. The five historical archive cases were exercised with Windows PowerShell and PostgreSQL 17.12 on Linux x86-64. The account-code, administration and lifecycle cases use the same PostgreSQL 17 image and archive helper. macOS and ARM64 remain untested.

The backend run stops at `b83c29e41f06` for prepare, upgrades to head, releases grants and runs `alembic current`, `heads` and an unfiltered `check` as the migrator. Expect one head at `b71c49e60ad2` and no new upgrade operations. The populated v1.4 suite also compares mapped definitions and checks the five functions, four triggers and effective privileges separately.

### Automated inventory

Count each Python test method and each [frontend health test](../frontend/tests/health.test.mjs) once. The first three rows partition discovery. Reruns, subtests, benchmarks and independent SQL probes add no tests.

| Group | Tests | Coverage |
| --- | ---: | --- |
| Isolated | 492 | Skipped without the integrity marker |
| Health | 5 | Backend health checks |
| Offline | 100 | No database required |
| Discovery | 597 | Isolated, health and offline |
| Opt-in | 35 | Eight historical, eleven v1.4, eight successor migration tests and eight logical recovery tests |
| Python | 632 | Discovery and opt-in across 21 projects |
| Frontend | 6 | Node health tests |
| Total | 638 | Distinct Python and frontend health tests |

Milestone 4.4C.1 adds three isolated checks. [HS44C-R01](../backend/tests/test_session_service.py) injects Argon2 mismatch and allocation statuses through the binding for real and dummy verification. It checks sanitized outcomes, committed state, all ten worker slots, pool reuse and subsequent authentication.

[HS44C-R02 and HS44C-R03](../backend/tests/test_review_contracts.py) use read-only mounts of this guide, the authentication contract and the Node health test source. R02 loads test IDs in a fresh process without the marker, matches every migration method to exactly one suite above and compares the inventory with this table. It counts unique top-level literal Node test names. Run the frontend suite separately to verify execution. R03 compares the documented input signatures with all installed public routines and checks ownership, security mode, search path and runtime execution rights. See the [remaining review scenarios](#review-regression-backlog).

Use [compose.integrity.yaml](../compose.integrity.yaml) on its own. It has a private
network, no published ports, read-only source mounts and PostgreSQL 17 storage in tmpfs.
Each run needs a new 32-character lowercase hex ID and fresh disposable passwords. The examples generate all five secrets. The backend setup requires both new role passwords.

### Windows PowerShell

Use a fresh shell. The commands generate test credentials in the process environment.

```powershell
$suite = 'backend'  # Select one suite from the tables above.
if ($suite -notin 'backend', 'safeguards', 'history', 'v14.Fresh', 'v14.RoundTrip', 'v14.Populated', 'v14.Credentials', 'sessions.Transition', 'sessions.Released', 'sessions.Change', 'sessions.Codes', 'sessions.Administration', 'sessions.Lifecycle', 'recovery.Lifecycle', 'recovery.Administration', 'recovery.Codes', 'recovery.Change', 'recovery.Parent', 'recovery.Released', 'recovery.Sessions', 'recovery.Staged') { throw "Unknown suite" }
$env:INTEGRITY_ID = [guid]::NewGuid().ToString('N')
$env:INTEGRITY_ADMIN_PASSWORD = [guid]::NewGuid().ToString('N')
$env:INTEGRITY_APP_PASSWORD = [guid]::NewGuid().ToString('N')
$env:INTEGRITY_MIGRATION_PASSWORD = [guid]::NewGuid().ToString('N')
$env:INTEGRITY_AUTH_PASSWORD = [guid]::NewGuid().ToString('N')
$env:INTEGRITY_OPERATOR_PASSWORD = [guid]::NewGuid().ToString('N')
$project = "hs_integrity_$env:INTEGRITY_ID"
$compose = @('--env-file', '.env.example', '-p', $project, '-f', 'compose.integrity.yaml')
$archive = $null
try {
    docker compose @compose config --quiet
    if ($LASTEXITCODE) { throw "Invalid test configuration" }
    docker compose @compose build test
    if ($LASTEXITCODE) { throw "Test build failed" }
    if ($suite -eq 'backend') {
        docker compose @compose build frontend
        if ($LASTEXITCODE) { throw "Proxy build failed" }
        docker compose @compose run --rm -T test
    } else {
        docker compose @compose run --rm -T provision
        if ($LASTEXITCODE) { throw "Provisioning failed" }
        $options = @('-e', "MIGRATION_TEST_ID=$env:INTEGRITY_ID")
        if ($suite -eq 'safeguards') { $options += @('-e', 'INTEGRITY_ADMIN_PASSWORD') }
        if ($suite -like 'v14.*' -or $suite -like 'sessions.*' -or $suite -like 'recovery.*') {
            $options += @('-e','INTEGRITY_ADMIN_PASSWORD','-e','INTEGRITY_AUTH_PASSWORD','-e','INTEGRITY_OPERATOR_PASSWORD')
        }
        if ($suite -like 'recovery.*') {
            $state = if ($suite -eq 'recovery.Parent') { 'v13' } else { $suite.Split('.')[1].ToLowerInvariant() }
            $archive = [IO.Path]::GetTempFileName()
            docker compose @compose run --rm --no-deps -T @options test python -m tests.migration_recovery $state
            if ($LASTEXITCODE) { throw "Fixture failed" }
            docker compose @compose cp backend/archive.sh integrity-db:/tmp/archive.sh
            if ($LASTEXITCODE) { throw "Helper copy failed" }
            docker compose @compose exec -T integrity-db sh /tmp/archive.sh backup hs_backup
            if ($LASTEXITCODE) { throw "Backup failed" }
            docker compose @compose cp integrity-db:/tmp/hs_backup.dump $archive
            if ($LASTEXITCODE) { throw "Export failed" }
            docker compose @compose cp $archive integrity-db:/tmp/hs_incoming.dump
            if ($LASTEXITCODE) { throw "Import failed" }
            docker compose @compose exec -T integrity-db sh /tmp/archive.sh restore hs_incoming "hs_restore_$state"
            if ($LASTEXITCODE) { throw "Restore failed" }
        }
        docker compose @compose run --rm --no-deps -T @options test python -m unittest -v "tests.migration_$suite"
    }
    if ($LASTEXITCODE) { throw "Test suite failed" }
} finally {
    docker compose @compose down
    if ($archive) { Remove-Item -LiteralPath $archive }
    if ($suite -eq 'backend') { docker image rm "$project-frontend" }
    docker image rm "$project-runner"
    Remove-Item Env:INTEGRITY_ID, Env:INTEGRITY_ADMIN_PASSWORD, Env:INTEGRITY_APP_PASSWORD, Env:INTEGRITY_MIGRATION_PASSWORD, Env:INTEGRITY_AUTH_PASSWORD, Env:INTEGRITY_OPERATOR_PASSWORD
}
```

### macOS

```sh
(
    set -eu
    suite=backend  # Select one suite from the tables above.
    case "$suite" in backend|safeguards|history|v14.Fresh|v14.RoundTrip|v14.Populated|v14.Credentials|sessions.Transition|sessions.Released|sessions.Change|sessions.Codes|sessions.Administration|sessions.Lifecycle|recovery.Lifecycle|recovery.Administration|recovery.Codes|recovery.Change|recovery.Parent|recovery.Released|recovery.Sessions|recovery.Staged) ;; *) exit 2 ;; esac
    export INTEGRITY_ID="$(openssl rand -hex 16)"
    export INTEGRITY_ADMIN_PASSWORD="$(openssl rand -hex 24)"
    export INTEGRITY_APP_PASSWORD="$(openssl rand -hex 24)"
    export INTEGRITY_MIGRATION_PASSWORD="$(openssl rand -hex 24)"
    export INTEGRITY_AUTH_PASSWORD="$(openssl rand -hex 24)"
    export INTEGRITY_OPERATOR_PASSWORD="$(openssl rand -hex 24)"
    project="hs_integrity_$INTEGRITY_ID"
    integrity_compose() {
        docker compose --env-file .env.example -p "$project" -f compose.integrity.yaml "$@"
    }
    archive=''
    trap 'integrity_compose down; if [ "$suite" = backend ]; then docker image rm "$project-frontend"; fi; docker image rm "$project-runner"; if [ -n "$archive" ]; then rm -f "$archive"; fi' EXIT
    integrity_compose config --quiet
    integrity_compose build test
    if [ "$suite" = backend ]; then
        integrity_compose build frontend
        integrity_compose run --rm -T test
    else
        integrity_compose run --rm -T provision
        set -- -e "MIGRATION_TEST_ID=$INTEGRITY_ID"
        if [ "$suite" = safeguards ]; then
            set -- "$@" -e INTEGRITY_ADMIN_PASSWORD
        fi
        case "$suite" in
            v14.*|sessions.*|recovery.*) set -- "$@" -e INTEGRITY_ADMIN_PASSWORD -e INTEGRITY_AUTH_PASSWORD -e INTEGRITY_OPERATOR_PASSWORD ;;
        esac
        case "$suite" in
            recovery.*)
                case "$suite" in
                    recovery.Parent) state=v13 ;;
                    recovery.Released) state=released ;;
                    recovery.Sessions) state=sessions ;;
                    recovery.Staged) state=staged ;;
                    recovery.Change) state=change ;;
                    recovery.Codes) state=codes ;;
                    recovery.Lifecycle) state=lifecycle ;;
                esac
                archive="$(mktemp)"
                integrity_compose run --rm --no-deps -T "$@" test python -m tests.migration_recovery "$state"
                integrity_compose cp backend/archive.sh integrity-db:/tmp/archive.sh
                integrity_compose exec -T integrity-db sh /tmp/archive.sh backup hs_backup
                integrity_compose cp integrity-db:/tmp/hs_backup.dump "$archive"
                integrity_compose cp "$archive" integrity-db:/tmp/hs_incoming.dump
                integrity_compose exec -T integrity-db sh /tmp/archive.sh restore hs_incoming "hs_restore_$state"
                ;;
        esac
        integrity_compose run --rm --no-deps -T "$@" test python -m unittest -v "tests.migration_$suite"
    fi
)
```

### Execution and isolation

Ordinary `python -m unittest discover -s tests -v` from the backend working directory
without `INTEGRITY_ID` skips the isolated group in the [inventory](#automated-inventory).
Health checks use the configured database. Offline tests include in-memory upgrade and downgrade SQL
generation. No opt-in migration module matches the discovery pattern.

The full backend run separates administrator provisioning from migrator-owned DDL,
then runs discovery. The backend and history test containers receive no administrator
password. Before fixture writes, the test engines check the dedicated host, generated database
name, PostgreSQL version, server marker, owner and login. The migrator creates and removes
the shared synthetic user and hotels, tests their protected fields and reads catalog metadata.
Database integrity tests roll back application writes on close. Business access, intake, complaint work and lifecycle tests
commit synthetic fixtures, exercise independent async sessions and remove the fixtures.
Expected database errors use savepoints and assert SQLSTATE plus the relevant constraint or column.

The [schema assertions](../backend/tests/schema_contract.py) compare PostgreSQL definitions
with model metadata and effective permissions with an independent allowlist. PostgreSQL
renders both sides of expression comparisons through EXPLAIN without ANALYZE.
User reads through SELECT, primary key lookup and membership navigation each use a fresh
identity map. Activation and verifier reads must raise and explicit restricted SQL must fail.
Async authentication fixtures use the verified disposable migrator in rollback-only transactions.
They reload records after clearing the identity map, opt in to digest and relationship loads,
and exercise database guards independently of ORM update guards. The [mapper test](../backend/tests/test_models.py) runs configuration in a
fresh Python process so earlier tests cannot hide mapper warnings.

### Credential checks

The backend suite includes ten [offline password tests](../backend/tests/test_passwords.py) and eleven [restricted credential tests](../backend/tests/test_credentials.py). For a focused run append `python -m unittest -v tests.test_passwords tests.test_credentials` after the test service name in the backend command. Use a fresh project for full discovery. The runner receives the disposable auth password as `AUTH_PASSWORD`. The isolated test runner also receives the disposable operator password for [27 lifecycle checks](../backend/tests/test_account_codes.py). The web backend receives neither operator nor administrator credentials. For a focused run use `python -m unittest -v tests.test_account_codes`. These tests exercise a private pseudo-terminal, live Vite requests, strict admission, account history, expiry, rollback, cancellation, uncertain acknowledgements and independently observed PostgreSQL waits.

The service uses real restricted connections. The guarded migrator supplies independent synthetic fixtures, checks committed evidence and holds a competing password update until PostgreSQL reports a blocked rehash. Concurrent upgrades synchronize after password verification. Commit failure and account rename exercise rollback. Synthetic identities and append-only audit evidence live until the disposable cluster is removed.

To reproduce the [password measurements](AUTHENTICATION.md#internal-credential-service), use a fresh backend project with the same build and cleanup. Replace only the backend run line with `docker compose @compose run --rm --no-deps -T test python -m tests.benchmark_passwords` in PowerShell or `integrity_compose run --rm --no-deps -T test python -m tests.benchmark_passwords` in the macOS block. The [benchmark](../backend/tests/benchmark_passwords.py) uses generated input without a database and prints only platform and aggregate measurements. Record native versus emulated execution separately.

### Session checks

The session service suite includes four [offline checks](../backend/tests/test_session_secrets.py) and 33 [isolated service tests](../backend/tests/test_session_service.py), including HS44C-R01. For focused verification append `python -m unittest -v tests.test_session_secrets tests.test_session_service` to the backend run command. The tests use the restricted pool and an independent guarded migrator to inspect committed sessions, timestamps, verifiers and events. They observe blocked PostgreSQL backends during six competing logins, credential changes and logout races. A conflicting event-table lock forces evidence failure without DDL. Injected failures distinguish rollback from loss of acknowledgement after a real commit. The latter leaves a committed row with no returned secret.

The [database contract](AUTHENTICATION.md#session-database-interface) runs under the actual application and authentication logins. Use the backend block with `python -m unittest -v tests.test_session_functions` after the test service for a focused run. A guarded migrator arranges synthetic lifetimes and competing account changes. Tests observe the exact blocked backend via `pg_blocking_pids`, including expiry while waiting. Equality uses the same private window predicate as the live functions with fixed arguments. No runtime clock override exists. The historical simulation remains alongside the real [password-change tests](#password-change-checks).

### HTTP checks

The backend block builds an isolated frontend too. It waits for the real Vite health proxy and a restricted backend after schema verification. Neither publishes a port. Keep the same build and cleanup for focused runs, appending `python -m unittest -v tests.test_browser tests.test_authentication_http tests.test_passwords tests.test_session_service` to the backend test invocation. The [offline checks](../backend/tests/test_browser.py) cover configuration and admission. The [HTTP suite](../backend/tests/test_authentication_http.py) uses FastAPI TestClient and two network tests through Vite, including synthetic login, same-origin restoration, denial and logout. No new dependencies. To check the frontend separately before teardown, run `npm test`, `npm ls --all` and `npm run build` using the same Compose options with `run --rm --no-deps -T frontend`. Use `run --rm --no-deps -T test pip check` for backend dependencies.

Milestone 4.5A.1 adds seven isolated methods and one offline method to the 485-test baseline. With 4.5C the 37 browser and HTTP tests comprise six offline checks and 31 isolated checks. The focused command also runs the existing password and session service modules. Subtests, focused reruns and proxy requests do not increase the inventory.

| Regression | Permanent evidence |
| --- | --- |
| HS45A-R01, R06 | Sequential application lifespans with the same browser cookie jar, missing configuration, credential startup failure, failed dummy generation, independent health and recovery. |
| HS45A-R02, R12 | Shared peer budget across login and confirmation, including lookup, verification and commit failures, expiry, ineligible requests and separate per-user limits across two devices. |
| HS45A-R03, R04 | Routing errors through FastAPI and Vite, cache headers, absence of redirects and rejection of ordinary and streamed GET content before lookup. |
| HS45A-R05 | Failed navigation after a committed replacement and rehash releases no bearer and performs no replay. |
| HS45A-R07, R08, R09 | Concurrent success, rejection, cancellation and outage, expired peer refunds, canonical origins, ambiguous cookies and repeated sensitive headers. |
| HS45A-R11 | [Password workers](../backend/tests/test_passwords.py) drain cancelled and queued jobs before shutdown and support fresh work afterward. |

HS45A-R10 remains deferred under the [frontend contract decision](AUTHENTICATION.md#http-contract). The existing OpenAPI route and redaction check remains active.

### Password change checks

Milestone 4.5C closes HS44C-R12. In the backend project append `python -m unittest -v tests.test_session_functions tests.test_session_service tests.test_authentication_http -k test_change` for 18 focused methods. Keep the separate [migration and recovery suites](#authentication-migration-tests).

- The database test holds a session lock past idle expiry. Nine service tests use real restricted transactions, observed blockers, competing replacements, both login orderings, single and global logout, stale credentials and suspension. They compare session, verifier, event and code state after injected failures and cancellation. Temporary rejecting constraints run only on the disposable database.
- Eight HTTP tests exercise the real proxy, membership preservation, zero hotels, strict requests, CSRF, cookie deletion, shared throttles, NFC equality, policy boundaries, worker failures and commit uncertainty. No automatic replay or new session follows a change.

### Administration checks

The [18 lifecycle tests](../backend/tests/test_authentication_lifecycle.py) exercise HS46-R01 private issuance, employee redemption, NFC rejection, continued suspension, review and revocation races. HS46-R02 uses synthetic event instants without changing the server clock. HS46-R10 observes checked issuance and standalone confirmation across suspension and password changes. HS46-R11 tests the fifth slot on separate connections, including rollback, mixed evidence and window boundaries. The two Lifecycle opt-in cases above cover populated histories and real logical recovery.

The [31 isolated tests](../backend/tests/test_administration.py) cover authenticated hotel operations, operator commands through a private terminal, evidence rollback and administrative races. They use independent PostgreSQL connections, observed blockers, bounded waits and the existing project marker. Scoped append-only events retain referenced fixture rows until disposable storage teardown. See the [reconciliation decision](AUTHENTICATION.md#global-access-and-review).

The [hotel recovery checks](AUTHENTICATION.md#hotel-authority) reject operator promotion of an active employee with no assignments. They verify that a different eligible person with a closed job receives a fresh manager membership and that subsequent replacement still requires normal settlement, repair and attribution.

### Authenticated business checks

Milestone 4.5B introduced [authenticated business tests](../backend/tests/test_authenticated_business.py). Milestone 4.5B.1 adds [authorization regressions](../backend/tests/test_authorization_regressions.py). For a focused run append `python -m unittest -v tests.test_authenticated_business tests.test_authorization_regressions` after the test service name in the backend block. Use the same guarded disposable setup and cleanup. The tests use login and passive restoration under the restricted authentication role. Only the migrator arranges fixture state. Accounts referenced by append-only authentication evidence remain until project teardown. The [inventory contract](../backend/tests/test_review_contracts.py) checks each group below against discovery.

| Group | Permanent evidence |
| --- | --- |
| TransactionTests (17) | **HS44C-R09 closed.** Observe the review lock through `pg_blocking_pids`, commit independent logout, check the same business PID and transaction after the wait and require no DML or changed evidence. Raise PostgreSQL 40001 in a separate statement after delivery flush and before COMMIT. Change the role and verify fresh session and actor checks. Revoke between 40P01 attempts. Revoke while deactivation waits for the target user and while manual restart waits for the analysis run. Cover hotel and replay waits, expiry, scope and login replacement, logout-all, cancellation, late rollback and lost acknowledgement. |
| SnapshotTests (4) | **HS44C-R10 closed.** Verify read-only REPEATABLE READ, one transaction and one session check. Revoke independently after authorization and hide the review. Use `last_7` to include setup across UTC midnight. Require the original workload and intake, rejection on a fresh report and changed data with a fresh login. Check activity timestamps, SQL shapes, departmental scope, bounded evidence batches and query budget. Fail the actor query and require a sanitized error without retry. |
| AuthorizationTests (8) | Reject cached UUIDs, synthetic adapters, credential proofs and mismatched pairs. Exercise zero and multiple hotels, current role, inactive scopes, disabled accounts, eviction, replay, redaction, storage failures and revocation across human service boundaries. |
| WorkflowTests (5) | Require independent critical approval, enforce route and inbox visibility, manage policy and eligibility, reconcile and evaluate mock analysis and preserve worker and evaluator execution after logout. |
| FixtureCleanupTests (1) | **HS45B-R01.** Fail a flush after committed setup. Require only the original failure, removal of both hotels and dependent rows, unrelated data and login evidence preserved, and reusable engines. |
| WriteBoundaryTests (4) | **HS45B-R03, R04, R06, R09.** Exercise deferred COMMIT rejection, logout while a complaint key blocks intake, cancellation inside the final validity query and logout after final authorization. |
| AuthorityTests (4) | **HS45B-R05, R07, R08.** Cover emergency manager self-deactivation, department reporting across logout and transfer, missing human identities and per-attempt writer binding. |

**Deferred rejection.** The verified disposable migrator installs a uniquely named, initially deferred constraint trigger and function for one synthetic complaint's assignment notification. PostgreSQL deliberately raises SQLSTATE 40001 during each actual COMMIT. This tests retry handling without establishing a naturally occurring serialization conflict. The test drops both objects in a `finally` block and repeats the assignment successfully. The earlier pre-commit statement and lost acknowledgement tests remain separate.

**Observation boundary.** The [approved write boundary](AUTHENTICATION.md#business-transaction-authorization) allows an authorized assignment to commit once if independent logout commits after the final successful session observation. Subsequent calls reject that session. Revocation visible at the required check still rolls back the whole operation.

**Terminal retry errors.** For the shared writer and the work, lifecycle, deactivation, policy and intake loops, inject psycopg 40001 and 40P01 errors at the final `auth_session_valid` query after real writes. SQLAlchemy wraps each injected error with the actual query parameters. Check three independently authorized transactions, complete rollback, pool cleanup and a terminal business error with no driver context, cause or custom attributes. These twelve subtests count as one method.

### Review regression backlog

The HS44C backlog remains separate. 4.5A adds permanent R05 and R08 in the session service tests and R11 in the HTTP suite. R06 has driver-level commit rejection and lost acknowledgement coverage for replacement with rehash. The deferred database evidence rejection remains open. R04 and R07 retain their migration and recovery scope. [R09 and R10](#authenticated-business-checks) are closed by 4.5B. [R12](#password-change-checks) is closed by 4.5C. The 4.4C review exercised R04, R05, R06 and R08 as temporary probes and checked the database primitives for R09 and R10. These probes do not count toward the [automated inventory](#automated-inventory). Use isolated storage and synthetic data for every scenario. See the [authentication delivery gates](AUTHENTICATION.md#delivery-and-acceptance).

#### Database and session follow-up

- **HS44C-R04 — Direct populated upgrade.** Before a routine developer upgrade, capture every historical record and the prepared v1.3 catalog. Upgrade through both successors in one operation and inject a PostgreSQL failure after the final Alembic revision update. Require exact rollback to prepared v1.3 with no surviving successor functions, triggers or tables. Retry successfully, verify no runtime execution before release, then release and verify privileges. Compare all historical fields, require null activation on legacy users and empty authentication tables, and run an unfiltered Alembic check.
- **HS44C-R05 — Opposite account switches.** Authenticate two users independently. Concurrently log each in with the other's previous bearer. Observe both PostgreSQL waits and verify deterministic user lock order and completion without deadlock. Exactly the two original sessions must retire and both new sessions must validate. Check the previous subject and corresponding login request ID on each replacement event. No unrelated account or session may change.
- **HS44C-R06 — Deferred commit failure.** On disposable storage only, defer rejection of required REHASH evidence until PostgreSQL commit. Replace an existing session while upgrading a historical-cost verifier. Observe issuance before rehash with the same original verifier and request ID. Require commit rejection, unchanged verifier, timestamps, sessions and evidence, continued validity of the old bearer, no returned transport result and no automatic retry. A subsequent normal login must succeed.
- **HS44C-R07 — Restored proofs.** The 4.6A archive case covers both token purposes, multiple session owners and the shared request ID. Retain the broader recommendation to archive multiple affected users with active and expired sessions. Include live, expired, used and revoked examples of both activation and password-reset tokens, respecting uniqueness constraints. Invalidate every unrevoked session and every unused, unrevoked token regardless of expiry or purpose. Preserve terminal records, verifiers, activation times and historical business data. Require one RESTORE revocation event per affected session owner with one shared request UUID. Inject a recovery failure and verify complete rollback with the destination still closed.
- **HS44C-R08 — Lost logout-all acknowledgement.** Commit logout-all successfully, then lose the acknowledgement. Require exactly one event and all intended revocations, a sanitized `CredentialsUnavailable` result, no automatic replay and no checked-out connection. Confirm revocation by fresh lookup and require fresh credential proof for subsequent login.

#### Integration follow-up

- **HS44C-R09 — Business lock waits (closed in 4.5B).** Through the trusted adapter authorize a protected operation, observe it blocked on an independent business row and commit revocation during the wait. Recheck on the same business connection after the wait. Deny the mutation with no partial business, history or notification writes. On a qualifying transaction retry repeat both session and actor validation. Reject fallback to an injected principal or cached UUID.
- **HS44C-R10 — Reporting snapshot (closed in 4.5B).** Authorize a report inside its read-only repeatable-read transaction, then revoke independently. Verify authorization and data share the pinned snapshot, the already authorized report can finish under snapshot rules and a fresh report fails. Require no activity renewal and no direct authentication-table access.
- **HS44C-R11 — HTTP failures and delivery (4.5).** Exercise success, incorrect proof, native verification failure, storage timeout, commit failure, uncertain commit and cancellation. Require generic 401 for invalid proof and sanitized 503 for operational failures, with separate accounting. Deliver cookies only after confirmed commit. Release no bearer on failed or uncertain issuance. Verify validation responses and logs omit submitted credentials and verifiers. Prevent automatic replay of failed mutations.
- **HS44C-R12 — Password replacement (closed in 4.5C).** Race an old-password login against replacement with multiple devices and outstanding proofs. Under the required locks revalidate the current password proof and original verifier. Enforce new-password policy. Commit the new verifier, revocation of every prior session including the initiating device, cancellation of outstanding activation and reset codes and attributed evidence together. Old proof cannot commit a login after replacement. Inject failure and require the original credential and entire session state to survive. After success require fresh authentication.

### Opt-in migration checks

All opt-in migration suites require matching `INTEGRITY_ID` and `MIGRATION_TEST_ID` and an empty
disposable public schema. Run provision alone first. The `--no-deps` flag on the test run
prevents the standard setup from installing the schema first. Never reuse a project
or run these modules against a development database.

The `safeguards`, `v14.*`, `sessions.*` and `recovery.*` suites explicitly pass the disposable administrator password to the test runner. The administrator creates temporary privilege and trigger drift inside transactions
that roll back. Migration guards run as the migrator. The suite compares visible definitions,
grants and seeds across `a137d82f0c49 → b83c29e41f06 → a137d82f0c49 → b83c29e41f06`
without relying on the migration's signatures or physical object identifiers.

The history run commits 86 synthetic rows including the lookup seeds across all 17 parent
tables. It injects a PostgreSQL error after enum conversion and compares the original
catalog, privileges, revision and rows after rollback. It retries, compares every original
column by primary key, checks backfills, installed definitions and application privileges, then verifies a populated
downgrade leaves v1.3 intact. The [frozen v1.3 expectations](../backend/tests/check_v13.py)
cover the exact offline DDL definitions compiled from the ORM at `9a25d76` and the
ordered PostgreSQL 17 catalog at `b83c29e41f06`. For mismatches compare the reported
group against that baseline in a fresh project. Do not regenerate signatures from head.
See [migration limitations](DATABASE.md#migration-and-compatibility).

### Discussion and inbox checks

The discussion and inbox suite includes four [offline input tests](../backend/tests/test_discussion_inputs.py), 12 [note and mention scenarios](../backend/tests/test_discussion.py), nine [inbox scenarios](../backend/tests/test_inbox.py) and ten [race and rollback tests](../backend/tests/test_discussion_races.py). For focused verification use the backend block above and append `python -m unittest -v tests.test_discussion_inputs tests.test_discussion tests.test_inbox tests.test_discussion_races` to its test command. Use a new disposable project for the full run.

Independent connections use barriers and PostgreSQL lock observations to exercise transfers, eligibility changes, link removal, simultaneous adds and edits, delivery during a bulk read and overlapping reads. Failure injection checks atomicity after flush and at commit. Synthetic fixtures include a structurally valid unauthorized mention to verify that a stored alert cannot grant access.

### Milestone 3.8.2 regressions

The [evidence tests](../backend/tests/test_evidence.py) exercise R01–R07 with deliberately inconsistent synthetic histories. The [SLA service tests](../backend/tests/test_sla_services.py) cover R07–R11, R15 and R18. The [lifecycle suite](../backend/tests/test_lifecycle.py) synchronizes independent sessions for R12–R13 and exercises replacement membership authority for R14. [Clock replay](../backend/tests/test_sla.py) covers R16–R17. Find individual cases by their lowercase review IDs.

Operational checks include repeated lock skips, a transaction-local timeout injected in a disposable test, cancellation after a notification write, loop recovery, last-manager emergency closure, and a 100-ticket page with 4,100 events. Query counts cover history and policy batching in a quiet hotel. They provide no latency guarantee under load. Discussion races cover bulk reads across reviews, and restoration tests retain historical attribution across transfers and replacement memberships.

### Analysis checks

The backend block includes [V13-04 and V13-16](ANALYSIS.md). For a focused run append `python -m unittest -v tests.test_analysis_contracts tests.test_analysis tests.test_analysis_races tests.test_analysis_recovery` after the test service name in the backend run command. Keep the random project, migration dependencies, server guard and cleanup. Configuration runs only for the selected synthetic fixtures. These modules exercise exact decimal routing, independent transactions, observed PostgreSQL lock waits, controlled clocks, redelivery, historical comparison, feedback and rollback. They never contact a model.

### Reporting checks

The [reporting suite](REPORTING.md#synthetic-examples-and-checks) includes four offline tests and 26 isolated cases. For a focused backend run append `python -m unittest -v tests.test_reporting_calendar tests.test_reporting tests.test_reporting_analysis` after the test service name in the backend command. Preserve the fresh project, normal migration dependencies and cleanup. V13-17 covers calendar boundaries, current and historical attribution, explicit human decisions, distinct feedback and SLA outcomes. Additional checks interleave independent writes with reporting, inspect transaction settings and count queries across history batches.

### Final pre-merge regressions

For the 14 focused checks, append the following arguments after `test` in the backend run command on a fresh project. Use a separate fresh project for full discovery.

```text
python -m unittest -v -k test_m0 -k version_bounded_batches -k test_local_midnight -k test_short_and_long_days tests.test_evidence tests.test_reporting tests.test_reporting_calendar
```

- M-01 / V13-13. [Evidence fixtures](../backend/tests/test_evidence.py) cover wrong-team reopening with emergency revocation, department-manager reactivation, membership timing, later replacements and version 1 history followed by version 2 events. [Reporting](../backend/tests/test_reporting.py) rejects a staff cancellation at minute five and excludes the apparent six-minute response even with a complete suffix.
- M-02 / V13-14 and V13-17. Reclassify before the five-minute limit. Compare outstanding and historical filters after response, late action, missing and late deadline establishment, revision, cancellation and reactivation. Verify ordinary and critical rates independently.
- M-03 / V13-17. Verify CET dates across both periods, Istanbul midnight, DST folds and gaps, and UTC batching across 105 reviews and 105 tickets. Full discovery also exercises skipped dates and report authorization.

### Acceptance scenario boundaries

Use the [demonstration guide](DEMO.md) for the focused two-complaint run and the
[3.9D matrix](ACCEPTANCE_TESTS.md) for current service evidence and gaps.

The following preserves the original 32 [v1.2 acceptance scenarios](DATABASE.md#acceptance-tests-for-implementation).
The current suite also covers scoped reads, manual intake, replay, classification, reassessment, queues, assignment races and the [v1.3 persistence delta](DATABASE.md#verification-boundary).

Milestone 3.6 exercises the [state graph](BUSINESS_LOGIC.md#complaint-lifecycle), replacement memberships, stale decisions, duplicate chains, local disablement, first deadlines, repair evidence and notification delivery. Independent transactions synchronize with barriers and PostgreSQL lock observations. Failure injection covers partially flushed repairs, commit failure and bounded retries.

Milestone 3.7 covers [clock examples](SLA.md#worked-examples), deterministic replay, legacy evidence, threshold catch-up, transaction rollback, evaluator contention and Critical Improvement decisions. The service tests supply database clock expressions at fixed instants. Run the backend block above to include all of them. To smoke-test the [evaluator](NOTIFICATIONS.md#running-the-evaluator) on a fresh disposable database, replace the backend test command in that block with the same command followed by `python -m app.business.sla_evaluator --batch-size 2`. Keep the same cleanup steps.

| ID | Database or ORM coverage | Deferred work |
| --- | --- | --- |
| D1 | Required intake fields, nonblank text, rating pairs and bounds | Intake input validation covered by offline tests |
| D2 | Case-insensitive uniqueness, whitespace, country format, extended tag storage, bulk timestamps | Real country, timezone and language validation, normalization |
| D3 | Cross-hotel department, membership, author, deletion, policy, reviewer and assignment FKs | Active status and authority |
| D4 | Assignment and SLA bundles, department/category scope, severity and deadlines | Eligibility and typed selection tested. Interval accounting and historical scoring tested |
| D5 | Active membership and policy replacement, closure time, unique origins, keys and sequence numbers, multiple matches | Replacement and decision protocols |
| D6 | Review and step scope, disposition and feedback shapes, pending predictions | Target agreement and correction validation tested |
| D7 | Active steps, layers, terminal fields, confidence, counts and JSON shape | Dispatch order and versioned payload validation tested |
| D8 | Event transitions, corrections, shared assignment key and old/new scope | Continuous timeline and agreement with snapshots |
| D9 | Creator/key/digest bundle, digest size, intake flag, unique and nullable keys | Manual hashes and replay covered. Prediction acceptance tested in 3.9B |
| D10 | Ten timestamp pairs, seed and bulk inserts, forward bulk updates, event time, deadline base, guarded clock regression and rejected backdating | Lock waits and service timing |
| V1 | Effective table and column grants, restricted user loads, row locks, DDL, metadata, append-only history, deletion, migration and check | Endpoint authorization |
| V2 | Fresh mapper configuration, persisted relationship changes, catalog definitions and Alembic comparison | Milestone 1 upgrade and downgrade/reinstall remain separate isolated migration checks |

| Backend scenarios | Service coverage and remaining work |
| --- | --- |
| A1–A3 | Mocked routing, thresholds and safe failure handling tested. Live interpretation deferred |
| A4–A6 | Reanalysis, matching, manual decisions and comparison with prior work tested |
| C1–C3 | Worker claims, expiry, retry and reconciliation races tested |
| C4–C5 | Assignment versus transfer, a claim blocked behind a transfer and rollback of a combined transfer and classification are tested. Tests also cover status contention, reciprocal duplicates and ownership repair on return |
| C6 | Tests verify service rollback on second history, notice and commit failures, retry and isolation from independent readers. Mock dispatch after committed intake is tested. |
| C7–C9 | Manual replay and concurrent creation covered. Prediction acceptance tested in 3.9B |
| S1–S2 | Authorization, redaction, visibility, suspension and restoration |
| S3 | Tests cover reassessment during policy replacement, retired categories and Critical Improvement re-entry. Interval scoring and authorized reporting are covered |
| S4–S5 | Team note visibility, transfer, historical membership, recipient boundaries and receptionist denial tested |
