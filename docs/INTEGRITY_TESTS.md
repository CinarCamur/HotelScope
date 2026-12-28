# Isolated database integrity tests

[Database v1.2](DATABASE.md#acceptance-tests-for-implementation) defines the scenarios.
The [integration suite](../backend/tests/test_database_integrity.py) uses the existing backend
image definition and unittest. Run from the repository root with Docker Compose.
Use [compose.integrity.yaml](../compose.integrity.yaml) on its own. It has a private
network, no published ports, read-only source mounts and PostgreSQL 17 storage in tmpfs.
Each run needs a new 32-character lowercase hex ID and three disposable passwords.

### Windows PowerShell

Use a fresh shell. The commands generate test credentials in the process environment.

```powershell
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
    docker compose @compose run --rm -T test
    if ($LASTEXITCODE) { throw "Backend suite failed" }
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
    integrity_compose run --rm -T test
)
```

### Execution and isolation

Compose provisions the logins, runs Alembic upgrade and check as the migrator, then runs
the full backend suite. The test container has no administrator password. Ordinary discovery
without `INTEGRITY_ID` skips the new class. The existing health tests still use their configured
database. Before fixture writes, both test engines check the dedicated host, generated database
name, PostgreSQL version, server marker, owner and login. The migrator creates and removes
the shared synthetic user and hotels, tests their protected fields and reads catalog metadata.
Each operational test uses an application session that rolls back on close. Expected database
errors use savepoints and assert SQLSTATE plus the relevant constraint or column.

The [schema assertions](../backend/tests/schema_contract.py) compare PostgreSQL definitions
with model metadata and effective permissions with an independent allowlist. PostgreSQL
renders both sides of expression comparisons through EXPLAIN without ANALYZE.
User reads through SELECT, primary key lookup and membership navigation each use a fresh
identity map. The [mapper test](../backend/tests/test_models.py) runs configuration in a
fresh Python process so earlier tests cannot hide mapper warnings.

### Acceptance scenario boundaries

The following covers all 32 [acceptance scenarios](DATABASE.md#acceptance-tests-for-implementation).
A database check verifies the indicated part only. Backend workflows remain deferred.

| ID | Database or ORM coverage | Deferred work |
| --- | --- | --- |
| D1 | Required intake fields, nonblank text, rating pairs and bounds | Input validation before persistence |
| D2 | Case-insensitive uniqueness, whitespace, country format, extended tag storage, bulk timestamps | Real country, timezone and language validation, normalization |
| D3 | Cross-hotel department, membership, author, deletion, policy, reviewer and assignment FKs | Active status and authority |
| D4 | Assignment and SLA bundles, department/category scope, severity and deadlines | Eligibility and policy selection |
| D5 | Active membership and policy replacement, closure time, unique origins, keys and sequence numbers, multiple matches | Replacement and decision protocols |
| D6 | Review and step scope, disposition and feedback shapes, pending predictions | Semantic consistency of predictions and feedback |
| D7 | Active steps, layers, terminal fields, confidence, counts and JSON shape | Dispatch order and versioned payload validation |
| D8 | Event transitions, corrections, shared assignment key and old/new scope | Continuous timeline and agreement with snapshots |
| D9 | Creator/key/digest bundle, digest size, intake flag, unique and nullable keys | Hash construction and replay equivalence |
| D10 | Ten timestamp pairs, seed and bulk inserts, forward bulk updates, event time, deadline base, guarded clock regression and rejected backdating | Lock waits and service timing |
| V1 | Effective table and column grants, restricted user loads, row locks, DDL, metadata, append-only history, deletion, migration and check | Endpoint authorization |
| V2 | Fresh mapper configuration, persisted relationship changes, catalog definitions and Alembic comparison | Milestone 1 upgrade and downgrade/reinstall remain separate isolated migration checks |

| Backend scenarios | What remains for services |
| --- | --- |
| A1–A3 | Review interpretation, two-layer routing, thresholds and safe failure handling |
| A4–A6 | Reanalysis, matching, manual decisions and comparison with prior work |
| C1–C3 | Concurrent replay, worker claims, expiry, retry and reconciliation races |
| C4–C5 | Transfer and status races, event continuity and repair on reopening |
| C6 | The suite rolls back a failed second history and reuses both keys. Service-level atomic submission, commit and worker visibility remain deferred. |
| C7–C9 | Receipt replay, changed payloads and concurrent manual creation or acceptance |
| S1–S2 | Authorization, redaction, visibility, suspension and restoration |
| S3 | SLA reassessment, historical targets and reporting |
| S4–S5 | Role eligibility, note visibility and receptionist permissions |
