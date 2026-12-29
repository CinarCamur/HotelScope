# In-app notifications

v1.3 delivery contract for [approved outcomes](../PROJECT.md#milestone-31-approved-outcomes). Persist one inbox row per eligible recipient membership and delivery identity. The [storage contract](DATABASE.md#notification-storage) defines the complete kind list, source shapes and uniqueness. No email, push, broker or external queue.

## Recipients and timing

Milestones 3.4 and 3.5 implement ROUTED, TRANSFER_REQUESTED, CRITICAL, IMPROVEMENT and ASSIGNED. Send to all eligible managers in each listed manager set. ASSIGNED goes only to the new owner, including self-claims. Clearing ownership sends no ASSIGNED notice. When the set is empty, log a diagnostic without guest content and preserve the work without adding a fallback recipient. Milestone 3.6 adds SUBMITTED, APPROVED, REJECTED, WITHDRAWN, REOPENED, REACTIVATED and FROZEN. Withdrawal intersects the original SUBMITTED deliveries with current eligible reviewers. Rechecking frozen work during membership closure uses the submission identity and the disablement instant. No delivery is generated for a direct resolution or cancellation. Milestone 3.7 adds THRESHOLD, ACTION_MISSED, DEADLINE_REQUIRED and FINAL_MISSED. Milestone 3.8 adds MENTION and the [inbox](#inbox).

Resolve recipients from active memberships under the hotel lock. Apply [current authorization](PERMISSIONS.md#information-boundaries) before inserting, listing, previewing, counting, linking or marking read. Deduplicate overlapping recipient sets. On reopening or reactivation without an eligible owner, notify all eligible department managers, falling back to all eligible hotel managers only if none qualify. Never send sensitive material to an ineligible fallback.

| Kind | Source and eligible recipients |
| --- | --- |
| ASSIGNED | Assignment event with a new owner → owner |
| ROUTED | Initial departmental route or direct transfer → receiving department managers |
| TRANSFER_REQUESTED | Advisory request → current department managers |
| SUBMITTED | Submission → independent approvers in department and hotel |
| APPROVED, REJECTED | Decision event → original submitter if still authorized |
| WITHDRAWN | Withdrawal event → previously eligible approvers who still have access |
| REOPENED, REACTIVATED | Return event → current eligible owner, otherwise manager fallback |
| MENTION | Active mention → named membership with access to that note |
| CRITICAL | Initial OPEN or correction entering CRITICAL → department and hotel managers immediately |
| IMPROVEMENT | Entering Critical Improvement while already CRITICAL → department and hotel managers immediately |
| FROZEN | Pending submission without an eligible owner after disablement or without an independent approver → hotel managers for review |
| ACTION_MISSED | Critical Improvement assessment → hotel managers strictly after the 24-hour boundary without timely credit, including on loss of provisional credit |
| DEADLINE_REQUIRED | Critical Improvement assessment → hotel managers as soon as a required final deadline is absent, including at exactly 24 hours. Approval remains blocked until recorded |
| FINAL_MISSED | Applicable FINAL_DEADLINE event → hotel managers when approved closure is late or still missing after target |
| THRESHOLD | Ordinary staff-budget assessment → recipients below |

For entries into Critical Improvement from a lower or unknown severity use one CRITICAL notice. If only type changes while already CRITICAL use IMPROVEMENT. An unrouted critical case reaches hotel managers. Immediate notices are independent of warnings. No automatic transfer of historical notices to replacement memberships.

## Resolution budget alerts

Use exact [staff time and budget](SLA.md#measurement-contract). A threshold p is reached when 100 × S(T) ≥ p × B. Compare durations before rounding. Only ordinary measured budgets qualify. Use absolute action and final deadline alerts for Critical Improvement. No percentage-based response warnings in this increment.

| Consumed | Eligible recipients |
| --- | --- |
| 50% | Tracking only, no row |
| 75% | Eligible assigned employee, otherwise all department managers, then all hotel managers if none |
| 90% | Responsible department managers, otherwise hotel managers |
| 100% | Hotel managers at exhaustion, even though exact completion is on time |
| 150% | Hotel managers again |

For late classification apply the original creation base immediately. Suppress new staff warnings while pending, resolved, cancelled, hidden or unmeasured. Preserve prior notices and breach evidence. On a pause or closure evaluate the outgoing running interval at the transition instant before switching state. Skip a just-reached 100% warning on exact on-time completion. Resume uses consumed time, never a fresh budget. Absolute Critical Improvement obligations continue during approval.

At first deadline entry, evaluate the resulting state. Preserve earlier deliveries and [late establishment evidence](SLA.md#critical-improvement). Do not backfill a DEADLINE_REQUIRED task for a target already recorded. An outstanding missed action still triggers delivery. Before a revision, check the expiring target for a missed final deadline.

## Delivery identity

- Ordinary event: hotel, recipient membership, kind and history event. Never use a timestamp as an event key.
- Mention: hotel, recipient membership and mention ID. An edit retains unchanged mentions, retires removed ones and inserts only newly added links. Re-adding after removal creates a distinct mention. Only the named [eligible membership](PERMISSIONS.md#discussion-access) receives a row. There is no fallback or other comment alert. Free text and display names have no delivery effect. Self-mentions and duplicate targets are rejected.
- Threshold: hotel, complaint, recipient membership, assessment history ID, clock and percentage. The assessment is the initial OPEN or latest effective policy reassessment CORRECTION. Policy ID alone is insufficient. Reopening, reassignment and resumption reuse the existing assessment. Reassessments create a new identity, including when returning to a prior policy. Re-evaluate immediately, including on a new assignment.
- Approved catch-up behavior applies on reassignment, state changes and scans. At each check compute the highest reached applicable threshold **per recipient** before excluding already delivered identities. Never backfill a lower threshold after delivering a higher one within that assessment. A single late scan may therefore notify an employee at 75%, a manager at 90% and hotel managers at 150%. Suppress a lower level for the same recipient even after a routing change. A genuinely new assessment may warn again. Replaying the same change cannot create another assessment.
- Critical Improvement assessment means OPEN if initially classified or the correction entering that combination. Maintain that identity for the same continuing obligation. A deadline revision has its own event for final alerts. Detect a missed target before replacing it. A manager task remains visible from the underlying condition even if the inbox row is read.

## Inbox

[InboxService](../backend/app/business/inbox.py) takes a trusted identity and a hotel ID. Every operation restricts the query to the current recipient membership and live authorized complaint under a live review. For MENTION it also checks the active link and current note visibility. Loss of a route or membership, parent deletion, hidden notes and removed links suppress inaccessible results before counting or pagination. If access returns, existing eligible rows retain their first read time.

- `inbox` accepts `state` of `all`, `read` or `unread` and a `limit` from 1 to 100 (default 25). Results use descending creation time then UUID. Pass the returned `next_cursor` as `after` until null. Each page checks current access. Refresh from the beginning for newer deliveries.
- `unread_count` counts visible unread rows. `detail` takes `notification_id`. Neither operation changes read state. List and detail expose only the notification ID, kind, creation and read times, clock and threshold where applicable, complaint ID and optional comment ID. Open those IDs through fresh authorized detail lookups.
- `mark_read` accepts one notification ID. `mark_many_read` takes 1–100 distinct `notification_ids`. Select explicit IDs from the inbox. There is no unbounded mark-all or unread toggle. A missing, foreign or inaccessible ID fails the whole batch identically. Repeating a successful request preserves the original timestamp.
- Writers share the hotel lock and take shared locks on selected reviews in UUID order. All source visibility changes lock those reviews for update. Recheck visibility after waiting and lock selected notification rows in UUID order. Set a common post-lock timestamp only on still-unread rows. Concurrent deliveries outside the selection stay unread. The batch commits once and returns only after success.

## Running the evaluator

The [backend evaluator](../backend/app/business/sla_evaluator.py) is an opt-in trusted process. A single sweep runs with `python -m app.business.sla_evaluator` inside the configured backend container. Add `--loop` for a sweep every minute and `--batch-size 100` to choose the page size (1–500, default 100). The loop runs one sweep at a time. There is no new Compose service and no automatic startup. These commands write actual notifications. For tests use the [disposable project](INTEGRITY_TESTS.md#execution-and-isolation).

For explicit evaluation call `run_batch(after=cursor, limit=100)` from trusted backend code. Start with null, continue with the returned `after` UUID and stop when it is null. Each page scans at most the limit plus one primary-key lookahead, including closed and hidden rows in that bound. Each live candidate gets a fresh transaction. The evaluator skips busy rows, suspended hotels and invisible parents and rechecks status after locking. A subsequent sweep starts from the beginning and revisits skipped work and new IDs behind the cursor.

Batch results report evaluated, skipped, unavailable and failed counts. Deadlocks and serialization failures get at most three attempts per candidate. Other failures roll back that candidate and allow the sweep to continue. One-shot execution exits unsuccessfully for failures. The loop retries on the next sweep. Replays use the same unique delivery keys. Command-triggered evaluations commit with the triggering changes. Scheduled checks never create targets or change a status.

## Execution and privacy

1. Persist event-related alerts with their source transaction. On conflict ignore only the expected delivery uniqueness collision. Roll back the whole operation on a required write failure. If no authorized recipient exists, never invent one. Leave the underlying work visible in the appropriate manager queue and report a safe operational diagnostic. Re-evaluate outstanding risks on eligibility changes.
2. A periodic command in the backend image scans live candidates with bounded batches. The opt-in loop starts a sweep once per minute, with no overlap in the same process. Select candidate IDs without taking complaint locks out of order. Start a short transaction per candidate, follow [lock order](BUSINESS_LOGIC.md#transactions-and-races), re-read evidence and access, then evaluate with a post-lock instant. Repeat scans safely after restarts. Detect risks at state changes as well as scheduled checks. Critical deadline exceptions must be checked even on pending work. No scheduler is needed for deterministic service tests.
3. Store identifiers and codes only. Generate safe previews without guest identifiers, text, location or note content. Hide ineligible rows and counts, including removed mentions or hidden parents. Recheck destination access on every click. Only the current recipient can set an unread row's read_at once. A repeat is a no-op. Reading never resets the delivery identity.
4. Verify overlapping evaluators, skipped intervals, reassessment, empty recipient sets, forced rollback, current versus former memberships, read isolation and removal of mention access. See [acceptance cases](BUSINESS_LOGIC.md#acceptance-scenarios).
