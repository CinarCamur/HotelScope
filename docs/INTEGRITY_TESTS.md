# Isolated database integrity tests

These instructions cover the existing v1.3 suites. The [planned authentication regressions](AUTHENTICATION.md#permanent-regressions) will extend them after 4.1. No v1.4 test project or command is available yet.

Run from the repository root with Docker Compose. Choose **one** suite per fresh project.
Repeat the whole shell block with a new ID for each of the other two suites.

| Suite | Execution and expected coverage |
| --- | --- |
| `backend` | Fresh upgrade through v1.2 to v1.3, Alembic check and all 355 discoverable tests, including 11 [acceptance workflows](ACCEPTANCE_TESTS.md), 30 [reporting checks](#reporting-checks), 31 [analysis checks](#analysis-checks), 35 [discussion and inbox checks](#discussion-and-inbox-checks), 15 [clock](../backend/tests/test_sla.py), 33 [SLA service](../backend/tests/test_sla_services.py), 21 [historical evidence](../backend/tests/test_evidence.py), 29 [lifecycle integration](../backend/tests/test_lifecycle.py), six [lifecycle rule](../backend/tests/test_lifecycle_rules.py), 31 [database](../backend/tests/test_database_integrity.py), 16 [business access](../backend/tests/test_business_access.py), 24 [intake](../backend/tests/test_intake.py), 25 [complaint work](../backend/tests/test_work.py), six [intake request](../backend/tests/test_intake_requests.py) and five [work rule](../backend/tests/test_work_rules.py) tests |
| `safeguards` | Seven [opt-in tests](../backend/tests/migration_safeguards.py) including 64 drift rejections across the two revisions and a seed-only downgrade and reinstall |
| `history` | One [opt-in regression](../backend/tests/migration_history.py) covering a populated parent, failure, rollback, retry and populated downgrade refusal |

Use [compose.integrity.yaml](../compose.integrity.yaml) on its own. It has a private
network, no published ports, read-only source mounts and PostgreSQL 17 storage in tmpfs.
Each run needs a new 32-character lowercase hex ID and three disposable passwords.

### Windows PowerShell

Use a fresh shell. The commands generate test credentials in the process environment.

```powershell
$suite = 'backend'  # Or 'safeguards' or 'history'
if ($suite -notin 'backend', 'safeguards', 'history') { throw "Unknown suite" }
$env:INTEGRITY_ID = [guid]::NewGuid().ToString('N')
$env:INTEGRITY_ADMIN_PASSWORD = [guid]::NewGuid().ToString('N')
$env:INTEGRITY_APP_PASSWORD = [guid]::NewGuid().ToString('N')
$env:INTEGRITY_MIGRATION_PASSWORD = [guid]::NewGuid().ToString('N')
$project = "hs_integrity_$env:INTEGRITY_ID"
$compose = @('--env-file', '.env.example', '-p', $project, '-f', 'compose.integrity.yaml')
try {
    docker compose @compose config --quiet
    if ($LASTEXITCODE) { throw "Invalid test configuration" }
    docker compose @compose build test
    if ($LASTEXITCODE) { throw "Test build failed" }
    if ($suite -eq 'backend') {
        docker compose @compose run --rm -T test
    } else {
        docker compose @compose run --rm -T provision
        if ($LASTEXITCODE) { throw "Provisioning failed" }
        $options = @('-e', "MIGRATION_TEST_ID=$env:INTEGRITY_ID")
        if ($suite -eq 'safeguards') { $options += @('-e', 'INTEGRITY_ADMIN_PASSWORD') }
        docker compose @compose run --rm --no-deps -T @options test python -m unittest -v "tests.migration_$suite"
    }
    if ($LASTEXITCODE) { throw "Test suite failed" }
} finally {
    docker compose @compose down
    docker image rm "$project-runner"
    Remove-Item Env:INTEGRITY_ID, Env:INTEGRITY_ADMIN_PASSWORD, Env:INTEGRITY_APP_PASSWORD, Env:INTEGRITY_MIGRATION_PASSWORD
}
```

### macOS

```sh
(
    set -eu
    suite=backend  # Or safeguards or history
    case "$suite" in backend|safeguards|history) ;; *) exit 2 ;; esac
    export INTEGRITY_ID="$(openssl rand -hex 16)"
    export INTEGRITY_ADMIN_PASSWORD="$(openssl rand -hex 24)"
    export INTEGRITY_APP_PASSWORD="$(openssl rand -hex 24)"
    export INTEGRITY_MIGRATION_PASSWORD="$(openssl rand -hex 24)"
    project="hs_integrity_$INTEGRITY_ID"
    integrity_compose() {
        docker compose --env-file .env.example -p "$project" -f compose.integrity.yaml "$@"
    }
    trap 'integrity_compose down; docker image rm "$project-runner"' EXIT
    integrity_compose config --quiet
    integrity_compose build test
    if [ "$suite" = backend ]; then
        integrity_compose run --rm -T test
    else
        integrity_compose run --rm -T provision
        set -- -e "MIGRATION_TEST_ID=$INTEGRITY_ID"
        if [ "$suite" = safeguards ]; then
            set -- "$@" -e INTEGRITY_ADMIN_PASSWORD
        fi
        integrity_compose run --rm --no-deps -T "$@" test python -m unittest -v "tests.migration_$suite"
    fi
)
```

### Execution and isolation

Ordinary `python -m unittest discover -s tests -v` from the backend working directory
without `INTEGRITY_ID` skips 261 isolated tests. The five health tests use the configured
database. The other 78 tests are offline, including in-memory upgrade and downgrade SQL
generation. Neither opt-in migration module matches the discovery pattern.

The full backend run provisions the logins, runs Alembic upgrade and check as the migrator,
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
identity map. The [mapper test](../backend/tests/test_models.py) runs configuration in a
fresh Python process so earlier tests cannot hide mapper warnings.

### Opt-in migration checks

Both migration suites require matching `INTEGRITY_ID` and `MIGRATION_TEST_ID` and an empty
disposable public schema. Run provision alone first. The `--no-deps` flag on the test run
prevents the normal migration service from installing head first. Never reuse a project
or run these modules against a development database.

Only `safeguards` explicitly passes the disposable administrator password to the test
runner. The administrator creates temporary privilege and trigger drift inside transactions
that roll back. Migration guards run as the migrator. The suite compares visible definitions,
grants and seeds across `a137d82f0c49 → b83c29e41f06 → a137d82f0c49 → b83c29e41f06`
without relying on the migration's signatures or physical object identifiers.

The history run commits 86 synthetic rows including the lookup seeds across all 17 parent
tables. It injects a PostgreSQL error after enum conversion and compares the original
catalog, privileges, revision and rows after rollback. It retries, compares every original
column by primary key, checks backfills and Alembic drift, then verifies a populated
downgrade leaves v1.3 intact. See [migration limitations](DATABASE.md#migration-and-compatibility).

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
