# HotelScope architecture

This document records the target design for the [first demo](PROJECT.md). Check the repository before assuming a service or command already exists.

## Confirmed technology stack

Use these choices when scaffolding HotelScope. Follow [AGENTS.md](AGENTS.md) for changes to the agreed architecture.

| Area | Technology | Role |
| --- | --- | --- |
| Frontend | React, TypeScript and Vite | Build typed UI components and run the development server and production build. |
| Styling and components | Tailwind CSS and shadcn/ui | Style the interface and customize reusable components. |
| Backend | Python and FastAPI | Validate requests and expose the HTTP API. |
| Database | PostgreSQL | Store reviews, complaints and their relationships. |
| Data access | SQLAlchemy | Map Python objects to database tables and manage transactions. |
| Schema migrations | Alembic | Apply versioned schema changes across developer databases. |
| Review analysis | OpenAI Decisions API and a reasoning model | Follow the [two-layer routing policy](#analysis-policy). |
| Local services | Docker Compose | Run the frontend, backend and database together on Windows and macOS. |
| Version control | Git and GitHub | Share code, migrations and documentation in one repository. |

## Development environment

Use one repository and Docker Compose for the frontend, backend and PostgreSQL on Windows and macOS. OpenAI is an external API. The root `index.html` is the project information page. Keep it separate from the application. Add directories as they become useful.

| Planned location | Responsibility |
| --- | --- |
| `compose.yaml` | Start all three services, connect them and persist PostgreSQL data in a named volume. |
| `frontend/` | Review entry and results. Send HTTP requests to the backend. |
| `backend/` | Validate input, persist reviews, call OpenAI, enforce routing rules and serve results. |
| `backend/tests/` | Test routing, persistence and API behavior using synthetic inputs. |

Use images for both amd64 and arm64. Avoid absolute host paths and host dependency folders. Use source mounts for development and keep dependencies inside containers. The browser must use a host-accessible API URL or a frontend proxy. The backend reaches PostgreSQL by Compose service name. Each developer has a separate local database. Share migrations and synthetic seed data through Git.

The first infrastructure milestone is a clean checkout that starts with `docker compose up --build` after documented local configuration. Verify that the UI can reach the API, the API can query PostgreSQL and a restart retains data. No paid API request should be needed for startup.

## Analysis policy

### Layer 1 — OpenAI Decisions API

Send one request with three independent questions about the same review. Each question must be answerable from the review alone.

| Type | Question | How the backend uses it |
| --- | --- | --- |
| Choice | Which department owns this issue, or is it No Complaint, Multiple Issues or Other? | Candidate route and choice confidence |
| Predicate | Does the review contain multiple distinct complaints? | Independent check for missed issues |
| Score | How severe is the reported problem overall? | Initial severity estimate for a single complaint |

Accept a clear single department only when confidence meets the configured threshold, the predicate indicates a single issue and the results agree. A clear No Complaint result requires no ticket. Ignore severity for that outcome.

### Layer 2 — Reasoning model

Escalate low confidence, Other, Multiple Issues, a positive or ambiguous multiple-complaint signal, and conflicting results. A high Choice confidence cannot override these checks. Give the reasoning model the review and ask for separate issues with department and severity for each. Validate the output against allowed values before writing any assignments. Keep unresolved cases available for manual review.

Treat refusals, malformed results and outages as incomplete analysis. Preserve the review and allow a retry without duplicating tickets. Treat guest text as untrusted data. Only backend code may change application state.

## Open decisions

The suggested Choice confidence threshold of 0.90 is an experiment. Calibrate it and the predicate cutoffs using labeled reviews. Check missed complaints, incorrect routes and escalation rate on held-out examples. Model IDs, score calibration and retry limits remain open. Standard OpenAI models can support later summaries. No extra model call is required for every simple case.

Reference: [OpenAI Decisions API guide](https://developers.openai.com/api/docs/guides/decisions).

## Milestone 4.1 authentication design

The [approved authentication architecture](docs/AUTHENTICATION.md) is partially implemented. React uses a dark charcoal interface with lavender controls, mint chart accents, locally bundled Inter and Lucide icons. Vite includes the synthetic dashboard preview only in development. The browser sends an opaque session cookie through the same-origin API proxy. FastAPI verifies credentials and persistent sessions through a separate restricted PostgreSQL login and constructs a request-scoped [IdentityProvider](backend/app/business/actors.py). Business operations use their restricted engine to check the bound session and resolve current authority inside each transaction. Health probes, worker authority and the two-layer analysis policy remain independent.

Milestone 4.2A implements [v1.4 persistence](docs/DATABASE.md#v14-database-infrastructure) and restricted database functions. Its [installation sequence](docs/AUTHENTICATION.md#migration-and-recovery) preserves both historical revisions and separates schema-owner provisioning from migrator-owned objects. Milestone 4.2B maps v1.4 in SQLAlchemy. Authentication relationships require explicit loading and point only from authentication records to business entities. The restricted business engine retains its existing user projection. Milestone 4.3 adds the [internal credential service](docs/AUTHENTICATION.md#internal-credential-service). Its short lookup and confirmation transactions surround bounded off-thread Argon2id work. Only the restricted authentication engine can request a conditional rehash. Milestone 4.4A adds [restricted session functions](docs/AUTHENTICATION.md#session-database-interface) on the same tables. Milestone 4.4B adds an [internal session service](docs/AUTHENTICATION.md#internal-session-service) on the credential pool. Issuance revalidates the original proof under ordered user locks before any conditional rehash. Both operations share a transaction and request UUID. The service releases the bearer secret only after commit. Milestone 4.5A adds [same-origin authentication](docs/AUTHENTICATION.md#http-contract) and a restricted navigation projection. Milestone 4.5B implements [business transaction authorization](docs/AUTHENTICATION.md#business-transaction-authorization). Milestone 4.5C adds [authenticated password change](docs/AUTHENTICATION.md#authenticated-password-change). After off-thread confirmation and hashing, one restricted call rechecks authority and commits replacement, code cancellation, session revocation and evidence together.

Milestone 4.6A implements [operator provisioning and employee redemption](docs/AUTHENTICATION.md#trusted-account-operations). An interactive Compose job uses a separate restricted operator login. The web service redeems single-use codes through the authentication pool, prepares credentials outside transactions and rechecks the grant and user under lock. No hotel authority is created by account activation.

Milestone 4.6B adds [administration](docs/AUTHENTICATION.md#hotel-and-account-administration). Business services use authenticated transactions for employment changes. Operator actions run on the tool connection alone. Both lock users before hotels. Recovery requires a person with no active local job. Reinstatement requires an exact list of individually approved retained memberships, rechecked eligibility and settled work. Each retained grant has attributed reconciliation evidence. Closed jobs require fresh grants.

Milestone 4.6C.1 assigns [per-user event order](docs/AUTHENTICATION.md#administrative-ordering) inside the existing serialization boundary. An explicit compromise declaration blocks reinstatement until a later [suspended credential replacement](docs/AUTHENTICATION.md#suspended-credential-replacement). The employee uses the reset route. Only a valid special grant admits comparison against the suspended verifier through the authentication pool. The business role and browser contract are unchanged.

## Milestone 3 service design

The [product decisions](PROJECT.md#milestone-31-approved-outcomes) govern the [v1.3 contract](docs/DATABASE.md#v13-contract). The repository includes the successor migration, ORM models, business sessions, actor resolution, scoped read projections and transactional [intake](docs/BUSINESS_LOGIC.md#intake-and-replay), [complaint work](docs/BUSINESS_LOGIC.md#complaint-work-and-queues) and [lifecycle](docs/BUSINESS_LOGIC.md#complaint-lifecycle) services. Milestone 3.7 adds [SLA calculation](docs/SLA.md#reading-results) and a [bounded evaluator](docs/NOTIFICATIONS.md#running-the-evaluator) using the same session infrastructure. Milestone 3.8 adds [discussion](docs/BUSINESS_LOGIC.md#internal-notes) and [inbox](docs/NOTIFICATIONS.md#inbox) services. They share the existing membership resolver, complaint scope, session factory and transactional notification writer. Milestone 3.9B implements [analysis ownership, the deterministic provider and human decisions](docs/ANALYSIS.md) without external requests. Milestone 3.9C uses one read-only repeatable-read snapshot per [report](docs/REPORTING.md) with the restricted business session and shared actor and ledger checks.

Use operation-specific Pydantic inputs with unexpected fields forbidden and SQLAlchemy 2 AsyncSession directly in services. Avoid a generic repository or CRUD layer. Extract repeated complex queries when needed. A public service operation owns one transaction. Nested operations share its session, flush for generated identifiers and leave the commit to the caller. Return a receipt only after commit. A failed history or required notification write rolls back the operation.

Resolve the actor through trusted application context. Only the isolated historical fixture substitutes a synthetic identity check. The runtime requires the session adapter from login or restoration. Check active membership and hotel scope inside the transaction, then apply [role rules](docs/PERMISSIONS.md). Retain the locking and replay rules in [the database contract](docs/DATABASE.md). For competing claims, lock and recheck the complaint before creating an assignment event. A losing claim must never overwrite the winner.

Before AI calls, mask personal information and omit unnecessary location and identity fields. Keep original review text under hotel-manager access. Accept multilingual input and generate issue titles and descriptions in the hotel's configured working language. The initial UI is English. Route uncertain translations to manual review. Only select active categories in the chosen department. Keep the two-layer routing policy above. Model outputs cannot set stay status or authorize actions.

The [starter catalog](docs/CATEGORIES.md) and four severity labels settle the demo vocabulary. Threshold calibration remains open. See [service scenarios](docs/BUSINESS_LOGIC.md) for implementation boundaries.

### Proposed transaction and integration boundaries

- The business engine uses the existing psycopg URL and restricted application role. The short-timeout health engine remains independent and Alembic runs synchronously as the migrator. No schema changes occur at startup. Domain schemas use the directly declared, locked Pydantic version.
- A public command starts a fresh session and transaction per attempt before any database lookup. Never share it between concurrent tasks. Validate UUIDs, dates, decimals, language tags, enums, nonblank fields and mutually exclusive inputs with Pydantic. Check authority, eligibility and current state against locked rows. Use explicit scoped queries and output projections. Never return a lazy ORM graph. Construct the response under authorization, release it after a successful commit.
- Internal helpers accept the current session. Flush parents before dependents and before relying on uniqueness released by closing a membership, policy or active step. Write explicit scoped IDs because normal navigation is view-only. Follow [lock order and recovery](docs/BUSINESS_LOGIC.md#transactions-and-races). Translate domain errors to HTTP only in future routes. A trusted authentication adapter supplies user identity. Synthetic tests can substitute that adapter.
- Separate pure clock, transition and recipient decisions from persistence. Keep periodic checks in a callable backend operation using the same database. Use a small scheduled invocation when automated delivery is introduced. No queue or separate platform is needed.
- Claim and first step preparation commit together. An escalation commits the first result and prepares the second step together. Final application is a separate transaction. Dispatch only after commit, outside all locks. Retain [expiry, retries and guarded ownership](docs/DATABASE.md#claim-routing-and-recovery). Keep Layer 1 to its three existing answers. Category and type are optional suggestions from validated issue output where available. Never add a mandatory call or fabricate a suggestion. Preserve unresolved translations for human review.
- Keep original multilingual input verbatim. Redact personal data in free text as well as structured fields before either layer. If safe masking or rendering is uncertain, withhold unsafe content for hotel-manager review. Use the configured working language for generated issue text, including safe Layer 1 templates. Store no raw provider transcripts. Suppress sensitive SQL parameters, guest text, credentials and model payloads in logs and errors. See [information boundaries](docs/PERMISSIONS.md#information-boundaries).
