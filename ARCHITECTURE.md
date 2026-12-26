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

The suggested Choice confidence threshold of 0.90 is an experiment. Calibrate it and the predicate cutoffs using labeled reviews. Check missed complaints, incorrect routes and escalation rate on held-out examples. Model IDs, department names, severity levels and retry limits remain open. Standard OpenAI models can support later summaries. No extra model call is required for every simple case.

Reference: [OpenAI Decisions API guide](https://developers.openai.com/api/docs/guides/decisions).
