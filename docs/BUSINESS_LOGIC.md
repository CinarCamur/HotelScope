# Milestone 3 business logic

[Product decisions](../PROJECT.md#milestone-31-approved-outcomes) are approved. The [schema](DATABASE.md#v13-contract) and internal read, intake, complaint work, lifecycle, SLA, discussion and inbox services are implemented. The remaining workflows, alert defaults and roadmap describe planned behavior. Keep the [approved architecture](../ARCHITECTURE.md#analysis-policy), [authorization boundaries](PERMISSIONS.md) and all compatible v1.2 guarantees.

## First executable scenario

1. Create an isolated synthetic hotel, active memberships, [catalog](CATEGORIES.md) and eight typed policies. A receptionist enters one IN_PERSON statement describing dirty sheets and broken AC with optional separate locations. Save one PENDING review, two OPEN tickets, keys, initial events and applicable alerts atomically.
2. Housekeeping and Maintenance see only their own issues. Two eligible employees claim the linen ticket concurrently. Exactly one wins. Include a department manager as one contender and count any assigned manager work. Work may start before classification.
3. Authorized managers confirm Housekeeping / Linen & Towels / LOW / OPERATIONAL and Maintenance / Air Conditioning / HIGH / OPERATIONAL. Exercise both manual triage during AI outage and confirmation of a linked suggestion. Compute applicable targets from original creation.
4. Resolve the linen problem independently. Submit the repair for approval. A different authorized manager rejects with reason, the owner resubmits and a different user from the submitter approves. Reception sees only the two receipt statuses. A hotel manager can trace both to the original statement. A later analysis requires comparison and cannot silently add tickets.

## Intake and replay

[Internal service](../backend/app/business/intake.py) operations use a trusted identity and [validated inputs](../backend/app/business/intake_requests.py). `submit_review` takes a hotel ID, source ID, original text, idempotency key, optional metadata and zero or more complaints. Use the IN_PERSON source ID for a visit. A review remains PENDING until a separate analysis operation acts on it.

For a later ticket, a hotel manager uses `AccessService.review_complaint_ids` to obtain the live list and passes it as `expected_complaint_ids` alongside the hotel ID, review ID and one `complaint` to `add_complaint`. Check matching replay before enforcing the list under the review lock. Refresh and review a changed list before a new creation. The list is a concurrency guard outside the fingerprint.

When a hotel manager supplies severity and type, snapshot an active matching [typed policy](SLA.md#policy-snapshots) at creation. Otherwise leave the policy and deadlines null. Later reassessment follows the [classification rules](#complaint-work-and-queues).

Inherit [v1.2 atomic intake and replay](DATABASE.md#review-intake-and-replay), including standalone keys, external-ID reservations, whole-batch rollback, fresh authorized lookup after unique races and guarded reconciliation. Keep human UUID v4 keys across retries. Reject duplicate keys within a payload. Preserve original text verbatim, compare UTC instants and exact rating pairs, and reject invalid precision before storage.

- Compare stay_status as an immutable review input. Omission normalizes to UNKNOWN. Accept it only from authorized human entry. For legacy reviews reject a replay claiming CURRENT or PAST. Do not derive type from stay status. Location is optional per issue, bounded to 120 characters, trimmed and nonblank if present. Do not add guest profiles.
- New manual tickets use immutable version 2. Retain the [version 1 encoding](DATABASE.md#review-intake-and-replay) including UTF-8, canonical UUIDs, explicit nulls and fixed array order. Version 2 hashes this ordered array with the same serializer and SHA-256: `[2, hotel_id, persisted_review_id, creator_membership_id, is_intake, title, description, initial_department_id, initial_category_id, initial_severity, originating_prediction_id, initial_location, initial_complaint_type]`. Only accepted inputs participate. Reception cannot supply classification overrides. Automatic creation has no creator, manual version, key or hash.
- On retry select the stored version for each original item. For version 1 require absent/null location and type inputs, then use the exact old payload. Do not accept a caller-selected version or fallback across versions after mismatch. Never reconstruct from mutable operational fields. Unknown versions fail closed. Include deleted intake items when comparing the exact unordered key and digest set, then apply the reserved-target conflict rule. Exclude later tickets. Never revalidate retired initial routes as new selections on matching replay.
- Assemble the authorized receipt inside the transaction and return only after commit. Replays do not append, reset clocks, dispatch analysis or regenerate notices. Commit the full intake before any worker can claim it. Preserve the review through later failed analysis.

## Complaint work and queues

Milestone 3.5 provides [internal commands](../backend/app/business/work.py) and [scoped queries](../backend/app/business/queues.py). All commands require hotel and complaint IDs, the current `expected_event_number` and a nonblank reason. Supply the version from a fresh queue or detail read. Only OPEN, IN_PROGRESS and REOPENED allow these writes. Commands return the complaint ID and final event number after commit. A stale version requires a new authorized read. There is no automatic replay of operational changes.

- `classify` patches severity, complaint type and category. Omission preserves the field. Explicit null clears it. Set `confirm` to record manager confirmation of a complete classification, optionally referencing a visible, decided `classification_issue_id`. The caller supplies accepted values. A suggestion never overwrites them. Changes of severity or type reassess automatically. Set `reassess` for an explicit policy refresh. Category-only changes preserve targets.
- `route` selects a different active department. A hotel manager can also route within `classify`. A department manager transferring out cannot classify for the destination. Transfers remove the prior owner and incompatible category. `request_transfer` records a proposed destination without granting access or moving work.
- `claim` assigns the current eligible membership. Managers use `assign` with an eligible `assigned_to` membership ID or explicit null for unassignment. Ownership changes leave confirmation and first response intact.
- `queue` includes visible actionable and pending complaints, oldest first by creation instant then UUID. Use optional `department_id`, `assignment` (all, mine or unassigned), `limit` (1–100, default 25) and the previous page's `next_cursor` as `after`. Unassigned means no owner, including unrouted work for hotel managers. Each page reflects current visibility. `detail` returns the [role-specific projection](PERMISSIONS.md#information-boundaries). The confirmation flag uses the latest classification or actual department, category, severity or type change.

The [SLA snapshots](SLA.md#policy-snapshots) preserve old and new terms for later breach calculations. Fixed Critical Improvement response and action targets remain visible after reclassification. Milestone 3.7 implements [interval scoring](SLA.md#reading-results), threshold alerts, new-owner catch-up and [escalation](NOTIFICATIONS.md#resolution-budget-alerts). No lifecycle transition or AI dispatch occurs in these commands.

## Classification and analysis

See the implemented [routing, recovery and human decision matrices](ANALYSIS.md).

Department determines ownership. Severity and OPERATIONAL or IMPROVEMENT determine targets. A category is optional when no active match fits. A past guest can report an active fault. A single review can have issues of both types.

- The receptionist can select an initial department but cannot classify. Before submission or resolution require a current department, severity and type. A manager must explicitly confirm or correct receptionist work. Staff may start owned work without classification. Hotel managers handle unassigned or cross-team triage. Department managers work only in their current scope.
- Persist suggestions on immutable analysis_issues. Extend versioned successful output validation to cover optional predicted category and type under the existing layer contract. Verify hotel, predicted department and category scope and known type codes. Never infer omitted predictions. Keep Layer 1 limited to Choice, Predicate and Score. A clear outcome may legitimately lack category and type. Layer 2 can supply optional fields alongside its individual issues. Keep uncertain translations and retired routes for review. Reject malformed output atomically. Mask input and validate safe issue text in the configured working language.
- Follow [reconciliation](DATABASE.md#outcome-and-reconciliation). With prior work, preserve predictions for comparison even after No Complaint. A hotel manager decides each pending issue once. MATCHED links an existing same-review ticket without changing its fields. CREATED requires explicit acceptance of genuinely new work. Preserve human corrections and predictions, including rejected candidates. Never overwrite a prior CREATED origin. No model may set stay status, authorize a change or duplicate a manual issue.
- For manual triage during outage, no prediction is required. Under locks append routing details for changed departments, CORRECTION for changed category, severity, type or targets and CLASSIFIED for explicit manager confirmation, even when values were already correct. Include reason, actor and instant. Reference the linked prediction only when actually used. Confirm against the latest route and classification. A later transfer or changed classification invalidates an earlier receptionist confirmation until a manager confirms the new values. An eligible manager can confirm in the same command. Reassess from original creation on type or severity change. Never require a fake correction or model result.
- For other intake a manager may supply complete values up front. A new automatic ticket retains its human-independent origin and approved routing rules. Validate completeness before closure. Keep feedback separate from correction and create it only for supported evaluation evidence. Never label a routine transfer as an AI error.

## Complaint lifecycle

Milestone 3.6 implements [LifecycleService](../backend/app/business/lifecycle.py). Pass hotel and complaint IDs plus the current `expected_event_number` for each command. Use the returned event number after commit or refresh the authorized detail. A repair may add several events. A stale decision requires a fresh read even when the solution text appears unchanged.

- Use `start` for initial work and resumption. Pass `solution` to `resolve` or `submit`. Use the queue or detail's `submission_event_id` for `approve`, `reject` and `withdraw`. A deadline event changes the version while retaining the proposal reference.
- Pass `reason` for rejection, withdrawal, `reopen`, `reactivate` and `cancel`. Cancellation also requires `cancellation_code` and, for DUPLICATE only, `duplicate_of_id`.
- A hotel manager can use `establish_deadline` with a reason and aware future `final_due_at` for an active or pending Critical Improvement obligation. This first entry and the [approval guard](SLA.md#critical-improvement) are implemented. Milestone 3.7 adds reasoned revisions and interim action entry under the same locking and version rules.
- [DeactivationService](../backend/app/business/deactivation.py) takes hotel and membership IDs plus a cleanup reason for `deactivate_membership`. Planned closure blocks on pending ownership or inconsistent evidence needed for cleanup. Explicit `emergency=true` revokes the local membership and retains frozen ownership. Both paths clear valid running assignments and reassess reviewer availability under the exclusive hotel lock. Emergency closure leaves an inconsistent ticket untouched, logs a diagnostic and exposes [manager cleanup](PERMISSIONS.md#information-boundaries). Required writes still commit together. `retire_department` rejects remaining active memberships or live running or pending work. Global account changes remain outside these services.

Only these 11 directed status edges are legal. Creation is a separate initial event. Rejection and withdrawal have distinct decision codes on one shared edge.

```mermaid
stateDiagram-v2
    [*] --> OPEN
    OPEN --> IN_PROGRESS : start
    OPEN --> CANCELLED : cancel
    IN_PROGRESS --> RESOLVED : direct solution
    IN_PROGRESS --> PENDING_APPROVAL : submit
    IN_PROGRESS --> CANCELLED : cancel
    PENDING_APPROVAL --> RESOLVED : approve
    PENDING_APPROVAL --> IN_PROGRESS : reject or withdraw
    RESOLVED --> REOPENED : reopen
    REOPENED --> IN_PROGRESS : resume
    REOPENED --> CANCELLED : cancel
    CANCELLED --> OPEN : reactivate
```

| Command | Required guards and atomic effects |
| --- | --- |
| Create | Initial STATUS event 1, optional route event 2 with detail, snapshots and applicable notices. No staff ownership at intake |
| Start or resume | Staff owner or supervising manager. Set first_response_at on first human start only, including unmeasured work |
| Direct resolution | Classified LOW or MEDIUM without outstanding permanent-approval obligation. Require nonblank solution in both snapshot and event. Set resolved_at |
| Submit | Classified HIGH or CRITICAL, or retained Critical Improvement approval obligation. Require permanent solution text. Append submission event with submitter and time. Leave final resolution fields null |
| Approve | Independent authorized manager, exact pending submission. Append APPROVE and submission reference. Block when a required Critical Improvement deadline is absent. Preserve late establishment. Copy submitted solution to resolving event and snapshot. Set resolved_at at approval |
| Reject | Independent authorized manager, exact pending submission and reason. Append REJECT and reference. Return to IN_PROGRESS |
| Withdraw | Currently authorized original submitter by immutable user identity, exact pending submission and mandatory reason. Append WITHDRAW and reference. Return to IN_PROGRESS |
| Reopen | Manager and reason. Preserve prior resolution event, clear current resolution fields and repair ineligible links. Return to REOPENED |
| Cancel | Manager and nonblank reason plus DUPLICATE, INVALID, AI_MISCLASSIFICATION, GUEST_WITHDRAWN or OTHER. Preserve prior events and targets |
| Reactivate | HOTEL_MANAGER and reason. Return to OPEN. Clear previous assignee triple even if still eligible. Retain active department, severity and type. Clear inactive routing and incompatible category with evidence. Keep cancellation history and prior consumption |

Lock and verify the undecided submission and expected sequence before deciding. Compare the original submitter and decision maker through immutable membership.user_id. Neither approval nor rejection is allowed by the submitter even under another membership. If nobody independent is available, retain pending work for review. No automatic approval. Each replacement proposal requires a new submission after rejection or withdrawal. Preserve every interval and solution. On rejection or withdrawal resume at the decision instant and repair disabled ownership before returning to active work.

While pending apply the [strict allowlist](PERMISSIONS.md#workflow-overrides). No replacement, reassignment, transfer, cancellation or classification change. Comments, mentions and required independent final-deadline evidence cannot change the proposal. Count reopening and reactivation independently. Deletion is a separate visibility control and cannot evade pending restrictions.

## Transfers, duplicates and discussion

- Assignment changes are allowed only on OPEN, IN_PROGRESS or REOPENED. Validate active department and recipient. Managers may assign eligible staff or department managers. A self-claim requires an empty owner and the caller's own team. Reject stale or unchanged pairs. Write the assignment triple together with the typed event detail and reason. Claiming does not start work.
- Transfer directly to a different active department in the same hotel with reason. Clear ownership, clear incompatible category with correction evidence, retain elapsed time and notify the receiving team. A staff transfer request is an advisory TRANSFER_REQUEST event with target and reason. It grants no access and never changes the route. A later manager transfer is a separate command.
- DUPLICATE requires a distinct live authorized original in the same hotel, possibly another review. The service accepts resolved originals and rejects cancelled or hidden originals. Require hotel-manager authority for cross-department references. Reject a target already marked as an active duplicate and prevent converting an original with active duplicate dependents into a duplicate. Recheck both sides under lock. A prior reactivated cancellation remains historical. Do not merge histories or equate recurring guest reports with duplicates.
- Preserve internal notes across transfers. Author edits require current note access and a live parent. Reconcile validated mention IDs in the same transaction. No edits to immutable operational evidence through comments. Use an expected content version on edit, such as the prior updated_at plus content equality. On a lost response read existing notes before retrying a non-idempotent add. Never infer comment duplication from identical wording. No attachments.

### Internal notes

Milestone 3.8 implements [DiscussionService](../backend/app/business/discussion.py). A complaint comment is one internal operational note. Its audience follows [historical authorship and current scope](PERMISSIONS.md#discussion-access). There is no audience selector, guest message, attachment or automatic broadcast.

- Supply `hotel_id` and `complaint_id`. Use `discussion` for ascending creation time and UUID order, with `limit` from 1 to 100 (default 25) and the prior `next_cursor` as `after`. Pass `comment_id` for `detail`, `edit`, `hide` or `restore`. Hidden notes stay out of ordinary reads even for managers. Keep the ID for authorized restoration.
- `add` accepts nonblank Unicode `content` verbatim and optional `mentions` (up to 100 distinct membership UUIDs). `edit` requires the previous `expected_updated_at` and `expected_content`, new content and the complete desired mention list. A stale version requires a fresh read. Mention changes alone advance the version. Only changed text sets `edited_at`. The schema holds the current wording, author and timestamps without a separate revision archive.
- The writer locks the live review, rechecks and locks its complaint, then locks the applicable note and active links in UUID order. The shared hotel lock stabilizes membership eligibility. A single post-lock instant records changes and [deliveries](NOTIFICATIONS.md#delivery-identity). Failure rolls them all back. Retry a known deadlock or serialization abort at most twice in fresh transactions. An uncertain commit requires a fresh lookup before another add.
- Notes never modify complaint history, ownership, proposals, first response, SLA evidence or deadlines. Keep manual verification and synthetic examples free of guest data.

## Transactions and races

Milestone 4.5B [validates the server-bound identity](AUTHENTICATION.md#business-transaction-authorization) in each human transaction. Recheck the same actor after resource locks before mutation, including on fresh attempts. A final session check after flush can still roll back the whole command. Keep [changes to access](AUTHENTICATION.md#changes-to-access) under the existing lock order.

Follow [service boundaries](../ARCHITECTURE.md#proposed-transaction-and-integration-boundaries) and [v1.2 lock order](DATABASE.md#lock-order-and-active-references) at READ COMMITTED.

1. For membership/account administration take affected users first. Lock hotel rows FOR SHARE for normal writes and FOR UPDATE from the outset for eligibility, retirement, suspension, policy replacement or other administrative changes affecting selection. Order multiple rows in each group by ascending UUID. Never upgrade a shared hotel lock in place.
2. Lock affected reviews before runs, steps, issues, complaints, comments and finally existing mutable mentions or notifications as applicable. For cross-review duplicate links discover both review IDs first, lock both reviews in order, then both tickets in order and recheck all conditions. Use the same order for scheduled evaluation. Serialize immutable history through the complaint lock, without requiring history UPDATE privileges.
3. After waiting refresh ORM identities explicitly or select fresh projected values before mutation. Recheck current authorization, ancestors, membership, eligibility, expected event number, submission identity and state. Scope all reads. A stale claimant cannot overwrite the winner. One approve/reject/withdraw command wins. Return a stale result to other contenders. A matching intake replay follows its own identity rules.
4. Acquire a single database wall-clock instant after locks. Update snapshots, event numbers, details, visibility, required feedback and notifications atomically. Flush changes in dependency order. Failure including commit failure returns no success. After a uniqueness race roll back the losing transaction before an authorized fresh lookup. Bound retries of idempotent database operations on deadlock or serialization failure. Never repeat external calls in that loop.
5. Close and flush a membership before replacement. Clear or replace active assignments with evidence first, subject to the [emergency exception](#complaint-lifecycle). Planned deactivation of a frozen assignee requires rejection or withdrawal first. Revalidate on resumption, reopening, reactivation and restoration. Keep closed attribution. Retain baseline soft-deletion, suspended hotel, analysis expiry and protected decision rules.

## Reporting contract

The [internal reporting service](REPORTING.md) uses scoped queries on current records and ordered evidence. Apply [permission filters](PERMISSIONS.md) before joins, counts and choices. Defer analytics tables. Use hotel-local calendar boundaries converted to half-open UTC ranges. Support today, last 7 or 30 calendar days including today, and custom dates. Compare the preceding equal number of local days for hotel managers. Use percentage points for rate changes. Preserve rating scales. Empty denominator means unavailable.

| Metric | Unit and cohort |
| --- | --- |
| Reviews and complaints | Distinct live IDs created in range counted independently. Include cancellations in volume and show separately. Use an existence filter for review counts filtered by related complaints |
| Backlog and assignment | Current OPEN, IN_PROGRESS, REOPENED and PENDING_APPROVAL. Separate pending from actionable workload. Count STAFF and DEPARTMENT_MANAGER owners. Show unassigned separately |
| Risk | Current distinct eligible active cases beyond each [target](SLA.md#response-and-breach-boundaries). Separate response, staff, action and absolute deadline risk. Preserve prior breach flags |
| Mean durations | First responses in range measure F − C minus pre-response cancelled intervals. Actual closures in range measure staff, approval and total elapsed separately. Exclude missing evidence and show its count |
| Compliance | On-time divided by eligible measured observations in the corresponding response or closure cohort. Separate action and final-deadline due cohorts with outstanding missed cases included, pending provisional and missing targets reported separately. Exclude currently cancelled and deleted work |
| Reopen and reactivation | Distinct tickets first resolved in range subsequently reopened by cutoff divided by distinct tickets first resolved in range. Separately count reopening and reactivation events by event date |
| Distribution | Filter by date, department, category, source, severity, type, status and SLA state. Current ownership for workload, event-time assignment for activity. Include unclassified and retired categories. Label review versus ticket source counts |
| AI | Explicit acceptances / human decisions. Structured corrections / feedback-evaluated predictions, counted once per issue. Independent accuracy evaluation remains deferred. Escalations / completed first steps. Mean completed run duration separately from step latency. Keep voluntary feedback separate from held-out evaluation |

Use present visibility throughout. Do not claim a historical snapshot of past deletion visibility. Never duplicate denominators through joins to mentions, decisions or repeated feedback.

## Acceptance scenarios

V13-01 through V13-03, V13-05, V13-06 and the access, classification, assignment and lifecycle portions of V13-07 through V13-12 have [automated coverage](INTEGRITY_TESTS.md). The discussion portions of V13-07 and V13-11 and V13-13 through V13-15 are also tested. V13-04 and V13-16 cover [synthetic configuration and mock analysis](ANALYSIS.md). V13-17 covers [authorized reporting](REPORTING.md). Keep [v1.2 cases](DATABASE.md#acceptance-tests-for-implementation) with [documented supersessions](DATABASE.md#verification-boundary). Use disposable PostgreSQL 17, synthetic data, mocked AI, committed fixtures and independent sessions with deterministic race barriers. Do not infer service guarantees from rollback-only persistence tests.

| ID | Exercise and expected result |
| --- | --- |
| V13-01 | Fresh install and populated v1.2 upgrade yield the same target catalog, enum order, expression definitions and narrow grants. Verify every pre-existing ID, instant, source, snapshot and fingerprint. Existing types and locations remain null, stay becomes UNKNOWN |
| V13-02 | Simulate failure during enum conversion. Verify atomic rollback. Reverse and reinstall an empty compatible database. Refuse populated downgrade before any change |
| V13-03 | Reject cross-hotel mentions, source/recipient mismatch, wrong predicted category, submission from another complaint, duplicate decision, invalid code and scope-0 versus typed policy mismatch. Attempt prohibited update, physical delete and version-1 history insert under runtime role |
| V13-04 | Seed two hotels twice. Assert 9 departments, 54 categories, eight typed policies per configured hotel, no duplicate codes or overwritten retirements. Retain existing scope-0 terms |
| V13-05 | Fail second intake history and required notice independently. No partial commit or worker visibility. Race identical keys, lose response, reorder items, transfer, correct, append a later item and replay. One authorized receipt. Changed stay, location, type, creator, external ID or original item set conflicts |
| V13-06 | Replay v1 after edits with absent new inputs. Reject added creation inputs and version fallback. Confirm v2 manual acceptance, intentional identical reports with distinct keys and reserved deleted targets |
| V13-07 | Exercise every permission row against own, sibling, foreign and disabled memberships. Check notes on transfer, manager-only notes, retained historical author, notification previews, dashboard choices, nested access and replacement membership receipt denial and the two-field department-manager review-only lookup |
| V13-08 | Race STAFF and DEPARTMENT_MANAGER claims, assignment versus deactivation and transfer versus status edit. Exactly one claim detail, correct workload, no stale edit. Reject HOTEL_MANAGER ownership and staff work without ownership |
| V13-09 | Start before classification, reject premature closure, confirm manually without AI and with a matched suggestion. Require department, severity and type, allow no fitting category. Validate preserved old values and reason even when suggestion is corrected |
| V13-10 | Exercise all 11 edges plus both return decisions and reject all other pairs. Race approve/reject/withdraw on the same submission. Exactly one decision. Forbid same-user approval and rejection across replacement memberships. Preserve all proposal texts and times |
| V13-11 | During approval block transfer, claim, reassignment, cancellation, proposed text change, severity/type edits and planned owner closure. Permit eligible notes, withdrawal and independent deadline evidence. Disable access immediately in an emergency. Show manager queue and repair on resumption |
| V13-12 | Cancel with each code. Reject foreign, hidden, self, cyclic and unauthorized originals. Race reciprocal duplicates. Reactivate only with hotel manager and reason. Clear prior owner, repair retired department, preserve type and severity, distinguish reopen counts |
| V13-13 | Reproduce every [clock example](SLA.md#worked-examples), including exact boundaries, same-time events, pre-response cancellation, late classification, prior breach, missing policy, concurrent policy replacement and repeated closed gaps. Assert conservation and unchanged first response |
| V13-14 | Confirm immediate Critical Improvement alert and five-minute response. Exercise provisional submission credit, rejection, withdrawal, alternate timely mitigation, missing plan, unfinished case with no action at 24 hours, blocked approval with absent required target, late establishment, justified extension after breach, reassessment and late independent approval |
| V13-15 | Race alert scans, cross several thresholds between checks, pause, resume and reassess. Verify per-recipient uniqueness, routing fallback, repeated read, revoked access, unchanged mentions and removal. Roll back required insert failure |
| V13-16 | Mock clear, mixed, uncertain, refused, malformed and expired attempts. Verify no extra Layer 1 call, redaction in both layers, multilingual fallback, no automatic duplicates, protected corrections, repeated acceptance and safe failed retries |
| V13-17 | Verify one review versus two complaints, empty denominators, transferred activity, both manager and staff workload, distinct correction counts, separate action/final compliance, local-day boundaries and percentage-point changes |

## Incremental delivery

Each slice ends with its own focused checks. Public APIs, live model calls and dashboards remain later integration work.

| Slice | Independently testable outcome |
| --- | --- |
| 3.1 | Documentation and technical review only. Obtain separate implementation and schema approval |
| 3.2 | Session boundaries, scoped reads and synthetic actor/eligibility fixtures on the baseline. V13-07 subset |
| 3.3 | Persistence delta and downgrade safeguards implemented. Typed demo setup (V13-04) delivered in 3.9B |
| 3.4 | Shared event and intake notification writers, atomic intake, creation snapshots, v1/v2 replay and receipts implemented. V13-05 and 06 |
| 3.5 | Classification, reassessment, queues, claims, assignments and transfers implemented. |
| 3.6 | Lifecycle, independent decisions, duplicates, local deactivation, first deadline and approval guard implemented. V13-10 through 12 except discussion |
| 3.7 | Interval calculations, Critical Improvement obligations, escalation, deadline revisions and periodic evaluation implemented. V13-13, 14 and alert portions of 15 |
| 3.8 | Discussion, mentions, inbox and access regressions implemented. V13-07, 11 and 15 |
| 3.9B | Implemented mock two-layer routing, reconciliation and feedback. V13-04 and V13-16 |
| 3.9C | Implemented authorized reporting queries and synthetic V13-17 coverage |
| 3.9D | [End-to-end service tests](ACCEPTANCE_TESTS.md) and [synthetic demonstration](DEMO.md) |

Keep unshipped workflows unavailable until their required evidence, timing, access and atomic alerts are complete. Defer attachments, shift scheduling, automatic allocation, formal transfer-request queues, email/push and analytics materialization.

## Decision register

Numbering follows the independent review. **Approved** means a product decision or clarification. **Design** is the proposed technical default authorized for specification, still subject to implementation review. **Confirm** flags a user-facing default for product review. **Later** means deferred integration or operational configuration. See incremental delivery above for implementation status.

| ID | Disposition | Contract |
| --- | --- | --- |
| D-01 | Design | AsyncSession for services, synchronous Alembic |
| D-02 | Design | Public operation owns transaction, internal helpers share it |
| D-03 | Design | Typed append-only submission and decision events |
| D-04 | Design | Derive intervals from evidence |
| D-05 | Design | Replace extended enums transactionally |
| D-06 | Design | Guarded empty-compatible downgrade |
| D-07 | Design | Explicit immutable manual versions 1 and 2 |
| D-08 | Design | Constrained notification codes |
| D-09 | Design | English synthetic configuration, no assumed existing language. Require explicit setup before generation |
| D-10 | Design | Historical immutable stay status |
| D-11 | Approved | Null type before classification is valid |
| D-12 | Approved | Never infer legacy type, preserve existing measured snapshots via scope 0 |
| D-13 | Approved | Manager confirms receptionist work |
| D-14 | Approved | Block incomplete resolution and submission |
| D-15 | Design | Immutable initial location |
| D-16 | Design | Optional bounded location text |
| D-17 | Approved | AI may suggest all four fields, manager confirmation and manual fallback |
| D-18 | Approved | STAFF and DEPARTMENT_MANAGER eligible, hotel manager excluded |
| D-19 | Approved | Staff own work first, managers retain supervision |
| D-20 | Approved | Independent user for approval and rejection |
| D-21 | Design | Escalate unavailable independent reviewer, never waive separation |
| D-22 | Approved | No pending transfer |
| D-23 | Approved | No pending cancellation |
| D-24 | Approved | Freeze pending classification, reasoned withdrawal allowed |
| D-25 | Design | Cancel only active work, reopen resolved work first |
| D-26 | Approved | Hotel-manager reactivation to OPEN with reason |
| D-27 | Approved | Always clear prior owner on reactivation, retain active department and severity/type |
| D-28 | Design | Advisory transfer request event |
| D-29 | Design | Canonical visible original only, no chains |
| D-30 | Design | Cross-department duplicate links require hotel manager |
| D-31 | Design | Current department manager may correct category |
| D-32 | Approved | Review-only ID and analysis status for the current creator membership, including later lookup |
| D-33 | Design | Retain manager-only notes and historical team rule |
| D-34 | Approved | Preserve terms and snapshots, typed policies prospective |
| D-35 | Approved | New unknown types unmeasured, historical snapshots retained |
| D-36 | Design | Explicit reassessment with matching current policy from creation |
| D-37 | Approved | Exclude resolved intervals from staff time |
| D-38 | Approved | Exclude cancelled intervals from staff time |
| D-39 | Approved | Exclude pre-response cancellation. Use the first applicable terms for previously unmeasured responses and retain the result |
| D-40 | Approved | Timely permanent submission provisionally qualifies, rejection or withdrawal invalidates its credit |
| D-41 | Approved | Separate absolute manager deadline on interim action or any unfinished case at 24 hours. Block approval until required target exists. Preserve late establishment |
| D-42 | Approved | Absolute action and final obligations survive approval waits and reclassification |
| D-43 | Later | No initial response percentage schedule, calculate response lateness |
| D-44 | Design | Exact completion on time, unfinished exhaustion warning at equality |
| D-45 | Approved | Preserve past breaches across revisions and cycles |
| D-46 | Design | Membership-specific recipient |
| D-47 | Approved through 3.7 | Notify all eligible managers listed for each implemented event |
| D-48 | Approved | For returns and 75% alerts notify the eligible owner, otherwise all department managers then hotel managers as fallback |
| D-49 | Approved | Highest reached level per eligible recipient per scan |
| D-50 | Design | New assessment identity with immediate reevaluation |
| D-51 | Design | Reopening preserves assessment and delivered identities |
| D-52 | Approved | Evaluate risk for a new assignee immediately |
| D-53 | Design | No eligible reader leaves a manager exception. Required persistence failure rolls back |
| D-54 | Design | First read timestamp, no unread toggle initially |
| D-55 | Approved | Retain historical links, validate additions and re-additions, reject self-mentions and duplicates. Suppress inaccessible deliveries |
| D-56 | Design | Callable evaluator and lightweight scheduled command |
| D-57 | Design | Generate safe previews on authorized reads |
| D-58 | Design | Approved labels with stable scoped codes |
| D-59 | Design | Preserve codes and historical labels, retire and replace rather than rename in this increment |
| D-60 | Approved | Current ownership for workload and event-time ownership for historical activity under current visibility and authorization |
| D-61 | Approved | Creation cohorts for volume and actual response and closure cohorts for durations |
| D-62 | Approved | Include cancellations in intake volume, report separately and exclude currently cancelled cases from compliance |
| D-63 | Approved | Distinct reopened ticket rate and separate reopening and reactivation event counts |
| D-64 | Design | Separate response, staff, action and final compliance |
| D-65 | Design | Separate feedback from representative evaluation |
| D-66 | Later | Calibrate models, severity, cutoffs, timeouts and retry settings on synthetic data |
| D-67 | Later | Test conservative masking before live dispatch, fail safely |
| D-68 | Design | Manual review for uncertain translation |
| D-69 | Later | Synthetic data only until retention, erasure and backup policy approval |
| D-70 | Approved B | Apply only validated department and severity to eligible automatic tickets. Preserve category and type suggestions and defer typed SLA until applicable |
| D-71 | Approved A | Keep v1.3 feedback and evidence. Defer dedicated category and type evaluation |

### Product confirmation queue

No outstanding item requires choosing a different schema in this proposal. Keep these defaults explicit and confirm before exposing the affected behavior.

- D-39 and D-47 through D-49 and D-52 are settled for the implemented clocks and alerts. See [SLA](SLA.md) and [notifications](NOTIFICATIONS.md).
- D-66 and D-69 remain later calibration and governance tasks. They do not block synthetic service fixtures.

- D-60 through D-63 are settled for 3.9C. See [reporting semantics](REPORTING.md).
