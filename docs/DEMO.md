# HotelScope backend demonstration

Milestone 3.9D exercises the [first service scenario](BUSINESS_LOGIC.md#first-executable-scenario)
with [executable tests](../backend/tests/test_acceptance.py). Each command uses a trusted
synthetic user and the restricted business session. There is no sign-in, HTTP business
route, dashboard or external provider. The test runner prints test results. The tables below
describe the records and projections asserted during the run.

## Reproduce the demonstration

Use Docker with Linux containers and Compose, a checkout with `.env.example` and access
to the required images and build dependencies. No host Python, guest data, development
database or API key is required.

1. From the repository root, copy the complete **backend** block from the isolated
   [PowerShell](INTEGRITY_TESTS.md#windows-powershell) or [macOS](INTEGRITY_TESTS.md#macos)
   instructions into a fresh shell or temporary script.
2. Before running it, replace only the backend test invocation inside the block with
   the matching line below. Retain setup, configuration validation, build and cleanup.
3. Expect one passing test. Repeat the whole block with a new generated ID for a second
   independent installation. To run all eleven workflows, change the final argument to
   `tests.test_acceptance`. Use the unedited block for full discovery.

PowerShell

```powershell
docker compose @compose run --rm -T test python -m unittest -v tests.test_acceptance.Acceptance.test_dirty_sheets_and_broken_ac
```

macOS

```sh
integrity_compose run --rm -T test python -m unittest -v tests.test_acceptance.Acceptance.test_dirty_sheets_and_broken_ac
```

The standalone [Compose file](../compose.integrity.yaml) provisions fresh logins,
upgrades to `b83c29e41f06` and checks the schema. It uses a private network, no
published ports, read-only source and PostgreSQL 17 data in tmpfs. The guard verifies
the generated database, server marker, owner, version and logins. The migrator
prepares fixtures, independently reads committed rows and removes the test hotels
and users. The shell cleanup removes the project and its runner image. A forced
shell or Docker shutdown can interrupt cleanup. In that case use the same project's
generated values and standalone file to finish the cleanup commands. Never use
a development project, global prune or a shared volume for this demonstration.

## People and setup

Start with an empty synthetic hotel in UTC. Explicit [demo configuration](ANALYSIS.md#synthetic-demonstration)
installs English, nine [departments](CATEGORIES.md), 54 categories and eight
[typed policies](SLA.md). The fixture supplies six distinct users and memberships.

| Actor | Demonstrated responsibility |
| --- | --- |
| Front Office receptionist | Submit one visit and check the limited receipt |
| Housekeeping manager | Confirm Linen & Towels and inspect the team report |
| Maintenance manager | Confirm Air Conditioning, read a mention and reject the first repair |
| Housekeeping staff | Claim, start and replace linen |
| Maintenance staff | Claim, start, discuss and submit two solutions |
| Hotel manager | Compare predictions, inspect hotel results and independently approve the revision |

## Follow the visit

The test fixes service clock expressions at 09:00 UTC on the next UTC day plus
the offsets below. No wall-clock waiting is necessary. The input is
“The sheets were dirty and the AC was broken.” with leading spaces and a trailing
newline retained. The source is IN_PERSON.

| Minute | Command and expected evidence |
| --- | --- |
| 0 | Submit the two manual issues together. Each has OPEN and initial assignment history, an empty owner and one ROUTED notice to its department manager. Replay returns the same IDs without additional records. |
| 1 | Dispatch the `multiple` fixture. Layer 1 escalates. Layer 2 produces two predictions. The run completes but the review needs comparison. Match both to existing tickets. |
| 2 | Department managers confirm LOW OPERATIONAL linen and HIGH OPERATIONAL AC. Retain the machine's MEDIUM linen severity and IMPROVEMENT AC suggestion separately. |
| 3 | Each staff member claims their team's ticket. Each receives an ASSIGNED notice. |
| 4, 6, 7 | Housekeeping starts at 4 and Maintenance at 6. The technician mentions the Maintenance manager. First read at 6 survives a repeated read at 7. |
| 12 | Linen resolves directly. Reception sees RESOLVED and IN_PROGRESS. |
| 20, 25 | Submit “Reset unit”. The Maintenance manager rejects it because the room is still warm. Work resumes. |
| 35, 45 | Submit “Replaced sensor”. The hotel manager approves that exact proposal. Preserve both decisions and solutions. Both queues are empty. |
| 50 | Manually reanalyse with `reordered`. Compare again and match the two new predictions. Verify unchanged operational records and human classifications. |

## Expected report and evidence

| Measure in minutes | Housekeeping | Maintenance | Hotel mean |
| --- | ---: | ---: | ---: |
| First response | 4 | 6 | 5 |
| Staff time from creation | 12 | 20 + (35 − 25) = 30 | 21 |
| Approval wait | Excluded | (25 − 20) + (45 − 35) = 15 | 15 |
| Total closure | 12 | 45 | 28.5 |

The report returns seconds, respectively 300, 1,260, 900 and 1,710. Response
limits are 60 and 10 minutes. Staff budgets are 1,440 and 60 minutes. Both
compliance rates are 2/2. One review produces two resolutions and zero active
tickets. Each team report accounts for one complaint without hotel analysis.
Reception sees only the review ID, analysis status and original complaint IDs
and statuses. Eleven notices include four SUBMITTED deliveries across two proposals
and two reviewers. The two runs give four completed steps, escalation 2/2,
four human matches out of four decisions and zero automatic creations.

The [mock](../backend/app/business/mock_analysis.py) follows the scenario selected by
the test. It does not infer intent from guest text. Thresholds are experimental,
masking is limited and no result measures model quality, production latency or
translation accuracy. See [live integration limits](ANALYSIS.md#privacy-and-live-integration)
and the [acceptance matrix](ACCEPTANCE_TESTS.md) for remaining work.
