# Service targets

The [approved clocks and critical obligations](../PROJECT.md#milestone-31-approved-outcomes) apply to the internal services. The following demo defaults are in elapsed time. A hotel manager replaces policies prospectively by hotel, severity and type. The Critical Improvement pair is fixed by the product requirement.

| Severity | First response | Operational resolution | Improvement target |
| --- | --- | --- | --- |
| LOW | 60 min | 24 hours | 14 days |
| MEDIUM | 30 min | 4 hours | 7 days |
| HIGH | 10 min | 1 hour | 3 days |
| CRITICAL | 5 min | 15 min | 24 hours |

An operational complaint needs a concrete service intervention, such as replacing cold food. An improvement concerns a lasting service change, such as broadening menu options. Stay status provides context only. A past guest may still report an active fault.

## Measurement contract

Use timezone-aware UTC instants, including weekends. Convert to local time only for display. Compare exact durations before rounding. Use one database wall-clock instant after locks per command, or a supplied fixed instant for pure calculation tests. Sort by event_number. Times never break ordering ties. A backwards event time or incomplete history is a data-quality error. Reject inconsistent new writes and flag legacy gaps rather than inventing intervals.

Let C be original complaint creation and T the evaluation instant. Select status events effective by T in sequence. Each event opens a half-open interval [its time, next status time), clipped at T. Equal-time events consume zero. Ignore assignment, correction and comment events when partitioning time. A withdrawal and rejection both end the current approval interval. At any T with a complete timeline:

| Measurement | Formula |
| --- | --- |
| Staff time S(T) | Sum interval durations in OPEN, IN_PROGRESS and REOPENED |
| Approval time A(T) | Sum durations in PENDING_APPROVAL, including a current partial wait |
| Closed time R(T) | Sum durations in RESOLVED |
| Cancelled time X(T) | Sum durations in CANCELLED |
| Conservation check | T − C = S(T) + A(T) + R(T) + X(T) |
| First response | F − C − X(F) at the first human IN_PROGRESS instant F, even when unmeasured |
| Total closure duration | For each resolution event at D, D − C. Use the latest resolution for currently resolved reports |
| Staff budget B | Assessed due_at − C |
| Staff remaining | B − S(T), signed |
| Effective deadline while running | T + B − S(T), equivalently due_at + A(T) + R(T) + X(T) |

Keep the assessed due_at unchanged throughout pauses. While paused, show remaining time and prior lateness. A future effective deadline depends on the actual resume time. Never add all historical pauses to an already adjusted deadline. Derive intervals initially from [typed events](DATABASE.md#history-evidence). Do not persist a mutable elapsed counter.

### Response and breach boundaries

- Assignment, AI, an intake route and a note never count as response. Set first_response_at once. Exclude every cancelled interval before F. Until F use T − C − X(T) as the response duration. Subsequent cancellations never alter a recorded response. Cancelled work itself stays out of active queues. Do not reset F.
- A completion exactly at its target is on time. An unfinished running obligation at equality reaches the 100% warning boundary. It is overdue strictly after the target. Compare that response duration against response_due_at − C. The effective response deadline while unanswered and active is response_due_at + X(T). Keep the stored base deadline unchanged. Compare S(T) against B for ordinary resolution. Suppress active staff warnings during pauses. Preserve prior breaches even if a later pause, policy change or closure removes current overdue status.
- Evaluate each assessment from C with all eligible pauses. At each assessment boundary evaluate the old terms up to that instant and the new terms from that instant. A tighter budget may be exceeded immediately. Score a completed response under the terms in effect at F. For a previously unmeasured response use the first applicable assessment after F. Preserve that result separately from later comparisons. A breach can be reconstructed from immutable targets, status times and assessment boundaries without a scheduler having run.
- Exclude deleted, cancelled and unmeasured tickets from ordinary compliance. Keep measured closed outcomes distinct from open overdue counts. Show incomplete evidence separately. Reopening and reactivation preserve the original F, budget, previous consumption and breach evidence. They never create a new assessment by themselves. Reclassification is explicit.

## Policy snapshots

Milestones 3.4 and 3.5 implement creation snapshots and explicit or classification-triggered reassessment. The queue distinguishes incomplete classification from missing policy. For present or previous Critical Improvement classification it reports a separate response base and absolute action target from creation, even without a configured policy. Milestone 3.7 adds [interval accounting](../backend/app/business/sla.py), breach reconstruction and [transactional escalation](NOTIFICATIONS.md#resolution-budget-alerts).

Use [PolicyService.replace](../backend/app/business/sla_policies.py) with hotel ID, severity, complaint type, both minute limits and `expected_policy_id` (explicit null for first setup). Only a hotel manager can configure typed limits. The returned ID identifies the new policy. Existing snapshots change only through explicit or classification-triggered reassessment in [complaint work](BUSINESS_LOGIC.md#complaint-work-and-queues).

1. For new measured work choose the active typed policy under the hotel lock. Snapshot its ID, response_due_at = C + response minutes and due_at = C + resolution minutes together. The initial assessment identity is the OPEN event. A missing severity, type or matching policy leaves the trio null for ordinary new work. Show an unmeasured reason. Continue recording work and response events.
2. Retire a policy and flush before inserting its replacement under the exclusive hotel lock. Existing assignments to that policy and terms remain valid. Do not silently attach a newly available policy. On explicit reassessment use the current matching policy from original creation. Record actor, reason, old and new severity, type and both policy trios as a CORRECTION. Its event ID becomes the new assessment identity. A change to a category alone does not reassess. Reject no-op corrections.
3. [Legacy severity-only snapshots](DATABASE.md#migration-and-compatibility) remain measurable using their original instants, even with null type. They are never selectable for new assessments. Explicit classification replaces that snapshot atomically with typed terms or a documented unmeasured state. Preserve the old terms in history.
4. Ordinary warning budgets apply to Operational and noncritical Improvement work. Critical Improvement uses the special obligations below. Its policy pair represents response and action, never a final closure target. Missing configuration must not suppress the approved five-minute and 24-hour obligations. Flag the configuration gap, evaluate those fixed product limits from C and keep policy fields all null until explicitly assessed. The recorded Critical Improvement classification is the evidence for this fallback.

## Critical Improvement

Milestone 3.6 records the first human start once and preserves ordered status events, decision references and original policy evidence across every cycle. [Lifecycle commands](BUSINESS_LOGIC.md#complaint-lifecycle) retain the approval obligation after reclassification. At or after creation plus 24 hours, or with interim evidence, approval requires a recorded hotel-manager deadline. A first future target can be entered while pending. An elapsed recorded target permits late closure with the original evidence intact. No target is inferred. Milestone 3.7 implements the following commands on the same service.

- `record_action` requires a nonblank `interim_measure`, `action_plan` and reason on running work. A supervisor or staff owner can use an established target. Only a hotel manager may pair the action with a first `final_due_at`. Both events commit together. No interim action resolves a complaint.
- `revise_deadline` requires a hotel manager, an existing target, a different future aware instant and a reason. Both deadline commands permit pending work. They advance the event number while retaining the proposal ID. All commands require the current expected event number.

For every `final_due_at`, supply an aware datetime or an ISO timestamp with Z or an explicit offset and at most six fractional digits. Numeric epochs, naive timestamps, nonexistent local times and excess precision are rejected. Comparisons use exact UTC instants, including both folds of a repeated local hour.

Use the response calculation above. The action and final obligations use absolute UTC deadlines independent of the staff pause clock. Record immediate manager notifications on creation or first classification into this combination, including late triage. Escalate missing evidence to hotel managers. Never close through an interim action.

| Obligation | Due | Qualifying evidence |
| --- | --- | --- |
| First response | Five response minutes, excluding pre-start cancellation | First human start |
| Mitigation or permanent action | C + 24 hours | Timely ACTION_PLAN with both interim measure and action plan, or timely permanent submission pending or approved |
| Permanent closure | Hotel-manager absolute final_due_at when required | Approval of a permanent submission by an independent authorized manager |

- A permanent submission by the action deadline gives provisional credit during approval. Approval confirms that credit at submission time. Rejection or withdrawal invalidates that submission's credit. Re-evaluate other qualifying actions against the original deadline. If none qualifies and the deadline passed, record a missed action even if later work succeeds. Timing never restarts. An interim measure alone, a note or a draft cannot qualify.
- The hotel manager sets a separate final deadline when recording interim mitigation, or for any case still unfinished at the 24-hour boundary. Pair interim evidence with an already established deadline or a hotel-manager deadline event in the same transaction. Never impersonate a manager. A pending submission can have its deadline established in advance. At the boundary require a manager task immediately if missing. An evaluator cannot manufacture a human decision. Track missing or late establishment explicitly. This independent deadline entry is permitted while approval freezes operational edits.
- A deadline event carries actor, instant, reason and an absolute future target. Retain every revision. Compare approval time, including every approval wait, with the latest applicable deadline. Reconstruct prior targets in event order. A justified extension cannot erase a breach already incurred. Show original, current and ever-breached outcomes. If approved without any separate obligation having arisen, report final-deadline compliance as not applicable. If a required target is missing, block approval until a hotel manager records it. Record late establishment by comparing the first deadline event time with the earlier of the interim action and the unfinished 24-hour boundary, using whichever applies. Keep that failure and any earlier breach reportable even after approval. Never backdate the event.
- An action at exactly 24 hours is timely. Escalate a missed action on the first check strictly after the boundary without timely credit, or immediately on later invalidation. Every unfinished case requires a separate target at the boundary, even without action or a pending submission. Retain targets and breach history on rejection, reopening and reactivation. Only a justified hotel-manager revision can extend them. Keep outstanding obligations visible through reclassification, including the approval requirement. Exclude currently cancelled work from operational compliance. On resumption check all elapsed absolute limits immediately.
- Report action compliance and final-deadline compliance separately from each other and from ordinary staff-budget compliance. Report provisional actions separately from confirmed outcomes. See [notification identities](NOTIFICATIONS.md#delivery-identity).

## Reading results

Authorized queue and detail items include `sla` at a common statement instant. The history query is bounded by each authorized event number. It returns timing evidence without solution text, issue text, plans or reasons. The result includes signed remaining durations, effective deadlines only for running clocks, measured first response or elapsed unanswered time, excluded time, approval waits, closed and cancelled durations, closure durations and the highest staff threshold reached. The critical section separates fixed response, action, establishment, original and current closure targets, and earlier breaches. Reclassification preserves critical obligations alongside applicable ordinary policy terms.

`UNMEASURED` means no applicable terms. `NOT_APPLICABLE` distinguishes a clock that does not apply, for example an ordinary resolution budget on Critical Improvement. The result is null when the ledger is unavailable, including missing events, backwards times, mismatched snapshots or incomplete policy corrections. No clock is inferred from the current active policy. A legacy severity-only snapshot with a continuous ledger remains usable. Missing historical details cannot be recovered from the v1.3 schema. The evaluator counts unavailable cases and skips their alerts. Operational writes reject inconsistent timing evidence.

Live commands, queues, details and scheduled checks validate historical actors against the membership referenced by each event, including closed memberships, and reconstruct department and ownership from assignment details. Approval requires an independent user and the original solution. An interim plan needs running work and a preceding deadline. Resolution time and wording must agree before reopening. Each measured assessment must agree with its own hotel-scoped immutable policy, including retired and legacy versions. A future event makes live timing unavailable.

For version 2 cancellations and reopenings, the original same-hotel membership must identify a hotel manager or a department manager supervising the route at that event. Only a hotel manager can reactivate. The event must fall between joining and deactivation, allowing equality. Later replacement, deactivation or transfer preserves valid history. Version 1 evidence keeps its legacy allowances. New events on a legacy ticket still require version 2 checks.

An unauthorized cancellation cannot subtract time from a response. A contradictory ledger makes timing unavailable throughout replay, excludes the outcome from compliance and blocks subsequent operational changes. [Emergency revocation](PERMISSIONS.md#workflow-overrides) still disables access and leaves unsafe assignment cleanup for manager review.

For deterministic clock replay call `calculate(ticket, events, instant)` with the complete current snapshot, its ordered timing evidence and an aware instant. The calculation recovers original terms backwards, captures the result at the requested instant and validates the remaining transitions, proposal references and final snapshot. A contradictory suffix invalidates the result. Pure clock fixtures alone cannot establish actor authority or verify missing policy records. See [reporting](REPORTING.md) for calendar cohorts and aggregated outcomes.

## Worked examples

### Repeated approval

A HIGH Operational ticket opens at 14:00 with 10 response minutes and 60 staff minutes. Start at 14:08. Submit at 14:40. Approval at 15:30 would yield 8 response minutes, 40 staff minutes, 50 approval minutes and 90 minutes to closure. If rejected at 15:30 instead, 20 staff minutes remain and the effective deadline becomes 15:50. Resubmit at 15:40 and approve at 15:45. The final totals are 50 staff + 55 approval = 105 elapsed minutes. Both decisions point to their own submissions.

### Withdrawal, cancellation and reopening

A HIGH Operational ticket opens at 09:00. Work starts at 09:04. Submit at 09:20, withdraw at 09:30, cancel at 09:40, reactivate at 10:40 and start at 10:45. Submit at 10:50 and approve at 11:00. Through approval, staff time is 20 + 10 + 10 = 40 minutes, approval is 20 and cancellation is 60. Reopen at 12:00, start at 12:05, submit at 12:25 and approve at 12:35. Staff time is now 65 minutes, approval 30, cancellation 60 and resolved time 60. Total closure is 215 minutes. The first response remains four minutes. The five-minute breach survives final approval.

### Cancellation before first response

An unanswered ticket opens at 08:00 with a ten-minute response target. Cancel at 08:03 and reactivate at 09:03. Its assessed response_due_at remains 08:10. The effective deadline is 09:10. Starting at 09:09 gives 69 − 60 = 9 response minutes. A later cancellation cannot change this result. For Critical Improvement the action deadline remains 24 wall-clock hours after creation.

If a Critical Improvement ticket becomes LOW Operational at minute one with a ten-minute response budget, the original five-minute response remains due. At minute seven an unanswered ticket matches the [overdue filter](REPORTING.md#visibility-and-filters). Starting then clears that outstanding response and preserves a critical breach alongside an on-time ordinary response.

### Late triage and a changed policy

Created at 08:00, started unclassified at 08:12 and classified HIGH Operational at 09:05 with no pauses. The response deadline becomes 08:10 and the assessed due_at becomes 09:00. Response was two minutes late and work is five minutes overdue immediately. A policy replacement at 09:06 cannot change either result.

### Critical Improvement

Created Monday 10:00, started 10:04. The action deadline is Tuesday 10:00. A permanent submission Tuesday 09:50 gives provisional credit. It remains pending at 10:00, so the hotel manager sets Thursday 12:00 for approved closure. Rejection Tuesday 11:00 invalidates provisional credit. Without another timely action the 24-hour obligation failed. A replacement solution approved Thursday 11:50 meets the final deadline. If an interim measure with a plan and the same manager deadline had instead been recorded Monday 18:00, the action would remain compliant despite the rejection. Approval Thursday 12:01 would miss the final deadline even if staff time was paused.

If no action or deadline exists Tuesday 10:00, request the missing target. An action at 10:00 still qualifies. At 10:00:00.000001 without timely evidence, escalate the missed action. An approver cannot close a later submission while the required target is absent. A hotel manager setting Thursday 12:00 at Tuesday 13:00 records a three-hour establishment delay even if no scan ran while the target was missing. Follow the [outstanding task rule](NOTIFICATIONS.md#resolution-budget-alerts). Approval Wednesday can meet the final target without repairing either earlier failure.
