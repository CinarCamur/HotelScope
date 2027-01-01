# Authorized reporting · Milestone 3.9C

[ReportService](../backend/app/business/reporting/__init__.py) builds a read-only management report for the academic demonstration. The [contracts](../backend/app/business/reporting/contracts.py) are internal Python inputs and outputs. [Session authorization](AUTHENTICATION.md#business-transaction-authorization) is integrated. Business HTTP transport and dashboards remain planned.

```python
from app.business.reporting import ReportService

report = await ReportService(identity).report(dict(
    hotel_id=hotel_id, period="last_7", compare=True,
))
response = report.selected.performance.response_sla.compliance
```

Supply the trusted identity adapter separately. Each report pins one read-only REPEATABLE READ snapshot with its observation timestamp. It checks the bound session once in that snapshot, then resolves the actor, filters and batched evidence there. The validity function still tests deadlines against database wall time when called. A committed logout after authorization does not interrupt this report. A fresh report rejects the revoked session. No activity renewal, authentication-table query or operational write occurs. The caller cannot choose a role, membership or observation time. Unknown fields and malformed inputs produce InvalidInput. Inaccessible scopes and unauthorized filter IDs produce AccessDenied without a lookup result.

## Visibility and filters

| Caller | Current snapshot and intake | Activity, durations, SLA and Critical Improvement | Review, source, AI and previous period |
| --- | --- | --- | --- |
| HOTEL_MANAGER | Live hotel and eligible roster | Hotel, event department and historical assignee breakdowns for ordinary performance | Yes |
| DEPARTMENT_MANAGER | Current live team and eligible roster | Only visible tickets and team activity. No historical membership breakdown | No |
| STAFF, RECEPTIONIST | No managerial report | No | No |

Re-resolve the live user, hotel, membership, role and applicable department inside every transaction. A replacement membership receives only its current rights. Apply [complaint visibility](PERMISSIONS.md) and exclude deleted reviews and complaints before reporting. A transfer removes the former team's access even for earlier periods. A receiving team can see its current queue clocks and its own activity. The team schema omits original content, review IDs, siblings, source information, machine results and comparison fields. No report returns reasons, plans, feedback comments or guest text.

- Required `hotel_id`. Optional `department_id` must be in the hotel and match the team for a department manager. Optional `category_id` must belong to the hotel and selected department when scoped. Retired catalog IDs remain usable. Only hotel managers may use a known `source_id` or request `compare=True`.
- `status`, `severity`, `complaint_type` and category select current values. `sla_state` selects whole tickets at observation using [verified SLA evidence](SLA.md#reading-results). Ordinary and retained Critical Improvement outcomes keep their own cohorts and denominators.
- A department filter selects current routes for intake, workload and related reviews. For activity it selects the event route. Other complaint filters narrow the visible ticket population before attribution. Review and attempt metrics use the existence of at least one matching live complaint when a complaint filter is present. This selects whole reviews, including all eligible analysis attempts on those reviews.
- Source and time filters operate independently. A review's creation date never dictates the complaint's creation date or a run's start date.

| SLA state | Include a ticket when |
| --- | --- |
| `overdue` | A running response or staff clock, including a retained five-minute response, is past target. Also include an outstanding missed action, a required deadline still missing past its establishment time, or an outstanding current final target past due. Equality and currently cancelled tickets are excluded. |
| `breached` | Any response or staff clock ever breached, an action was missed, establishment is late or a final target was breached. This includes current misses and preserves failures after late action, extension, closure or reclassification. |
| `measured` | A response or staff clock has a known target, including the fixed critical response. |
| `unmeasured` | An applicable response or staff clock lacks terms. A partially measured ticket can also match `measured`. |
| `unavailable` | Replay cannot verify the ledger. This is the only SLA filter that matches contradictory evidence. |

A provisional timely submission keeps action credit while pending. It cannot clear a separate overdue final target. A missing mandatory deadline remains MISSING in final compliance even when establishment is overdue. Cancellation suppresses current risks and scoring. Historical selection does not reinstate cancelled outcomes in denominators.

## Calendar and consistency

Each request opens one PostgreSQL REPEATABLE READ, READ ONLY transaction under hotelscope_app. The first snapshot query obtains the database statement timestamp. All pages, evidence, decisions and comparisons share that observation. Writes committed later become visible on a fresh request. Historical cohorts use visibility at observation. They cannot recover what a user could have seen at a past date.

One Python `ZoneInfo` instance interprets the stored identifier for boundaries and all review and complaint dates in both periods. No alias rewrite or fixed-offset fallback applies. For example, `CET` places 2027-07-04 22:30 UTC on July 5 for both. An unknown zone fails validation. The report fails if a daily key would fall outside its window's inclusive local dates.

[Calendar windows](../backend/app/business/reporting/calendar.py) use the configured hotel timezone. `today` is the default. `last_7` and `last_30` include today. For `custom` supply inclusive ISO dates `start` and `end`, in order, through today at most. Resolve local midnight on each side independently. Use the earlier fold at repeated midnight and the first valid instant following a missing midnight. A skipped day can be empty. UTC intervals are half-open. Today's stop is capped at one microsecond after the observation to include equality at PostgreSQL precision.

The preceding period covers the same number of full calendar dates immediately before the selected dates. Comparing a partial day to a full day can affect volume. Snapshot metrics have no prior value. Changes include absolute count deltas and 100 × delta / previous for reviews, complaints, attempts, predictions and lifecycle activity. Zero baseline yields null percentage change. Rates use current percent minus previous percent in percentage points, null if either is unavailable. Subgroup rates remain available in both periods.

## Metric dictionary

### Current operations

- `workload.by_status` counts distinct current OPEN, IN_PROGRESS, REOPENED, PENDING_APPROVAL, RESOLVED and CANCELLED tickets regardless of reporting dates. Sum the first three for actionable. Add pending approval for backlog. Department and assignment distributions count backlog. Active STAFF and DEPARTMENT_MANAGER memberships include zero loads. UNASSIGNED means no route or no owner in its respective distribution. INELIGIBLE keeps a retained owner outside the active roster separate. Unassigned workload includes unrouted tickets.
- `outstanding_approval_seconds` maps visible pending complaint IDs to seconds since the current verified submission. Missing evidence increments unavailable_waits. Earlier rejected or withdrawn proposals contribute only to cumulative approval time.
- Response and staff state histograms describe the current clocks, including PENDING for unfinished running or paused clocks. Overdue counts are current running obligations strictly past target. Historical breach counts use the verified ever-breached flags even after assessment changes. Unavailable ledgers are counted separately. Cancelled tickets stay out of active risks and scoring.
- `review_status` counts live reviews by current PENDING, PROCESSING, FAILED, NEEDS_REVIEW (awaiting reconciliation) and COMPLETED state across all dates.

### Intake

Count live review and complaint IDs separately by creation time. Daily maps use local dates and omit zero days. A missing breakdown key means zero. Review source and complaint source counts have separate units. Intake includes currently cancelled tickets, shown in current_status. Current department, category, severity and type describe the creation cohort **as classified now**. Group by stable UUID or enum. Null selections are UNCLASSIFIED, including undocumented legacy types. Reserve UNKNOWN for unavailable attribution. Retired category references remain under their original ID.

For completed reviews without any live noncancelled complaint, count two independent facts. Confirmed No Complaint requires the latest explicit human NO_COMPLAINT or, absent a human decision, a completed machine NO_COMPLAINT. Cancelled-only means live tickets exist but all are cancelled. A cancellation alone never establishes No Complaint. A subsequent explicit decision can support both facts. Missing evidence supports neither inference.

### Activity and durations

Use [verified ledger replay](SLA.md#reading-results) and ordered assignment details. Never substitute the current owner for a missing historical assignment. An explicit empty route or owner is UNASSIGNED. A legacy gap is UNKNOWN and receives no team attribution. Use the event number to order equal-time events. The responsible assignee can differ from the acting manager. Durations measure the whole complaint through the relevant event, without allocating partial time to individual teams.

| Metric | Cohort and calculation |
| --- | --- |
| First response | First human start in range. Mean creation-to-start seconds excluding pre-start cancellations |
| Staff resolution | Currently resolved with latest resolution in range. Mean cumulative actionable seconds |
| Approval wait | Same closures with at least one submission. Mean cumulative pending seconds, including rejected and withdrawn intervals |
| Total closure | Same closures. Mean seconds from original creation through latest resolution, including pauses |
| Resolution, reopening, cancellation, reactivation | Count each corresponding status event in range. Reactivation is CANCELLED to OPEN |
| Transfers and severity changes | Count changes between distinct departments under the arriving route and corrections changing a prior severity. These are operational events independent of prediction feedback |
| Distinct reopened tickets | Tickets first resolved in range with any later reopening through observation / distinct tickets first resolved in range, attributed at first resolution |

Means expose count, excluded and seconds. A zero count yields null. Unmeasured targets do not prevent verified durations. Contradictory or missing ledgers contribute no inferred events. Snapshot response and resolution timestamps can identify unavailable exclusions, never successful activity. When first resolution cannot be reconstructed, a current resolution in range is counted as an unknown exclusion. The overall unavailable-ledger count covers gaps that cannot be placed in a period.

### Compliance

Every rate carries numerator, denominator, excluded observations within the candidate cohort and percent (0–100). A zero denominator yields null. No rounding precedes comparisons. Ordinary response and staff compliance use the actual response and latest closure cohorts above. Count ON_TIME / measured completed and LATE / measured completed. The verified response clock includes the fixed Critical Improvement response where applicable. Critical Improvement has no ordinary staff budget. Completion at equality is timely.

UNMEASURED means no applicable terms were recorded, UNAVAILABLE means unreliable evidence and NOT_APPLICABLE means the clock does not apply. These states, current cancellations and undetermined outcomes never enter ordinary denominators. Pending and open overdue clocks are reported in the snapshot. Cohort ever_breached counts preserve earlier breaches even if current terms now score on time.

### Critical Improvement

Use the [existing fixed obligations](SLA.md#critical-improvement), including after reclassification, reopening or reactivation. Currently cancelled work is excluded from compliance. Cohort outcome counts preserve provisional and missing states. ON_TIME / determined and (LATE + OVERDUE) / determined include outstanding misses. Attribute due cohorts to the route effective at the deadline, after events at that instant.

- Five-minute response uses actual first starts, plus unanswered obligations due in range. Account for pre-response cancellation. The snapshot also reports outstanding overdue responses.
- Absolute action uses creation plus 24 hours. Timely interim action or approved timely submission succeeds. Pending timely submission is provisional. Rejection or withdrawal removes that credit unless other evidence qualifies. Count missed obligations after the boundary, including late action.
- Final closure uses the latest applicable absolute target and separately the original target. Missing mandatory deadlines enter the required-date cohort as MISSING and remain excluded. Cases without a required or established deadline have no due cohort. Pending obligations at equality remain undetermined. Approval is the qualifying closure.
- Count late first establishments and revision events by event date. Snapshot fields count tickets with missing targets, established-late targets, revisions, outstanding final breaches and historical final breaches. Extensions preserve prior failures. An unavailable ledger cannot establish a special obligation.

## Analysis and feedback

Hotel managers only. Select attempts by start time. Outcomes reflect persisted machine status. Successful means COMPLETED. FAILED, PROCESSING and NEEDS_REVIEW remain distinct. Reconciliation can complete a review without rewriting the run. Mean completed run seconds are separate from mean completed step latency in milliseconds.

Count recorded Layer 1 and Layer 2 steps, including prepared steps. These are execution records, not proof of provider delivery. Escalation is completed Layer 1 ESCALATE outcomes / completed first steps. Group by layer, model, prompt and available policy version. Unknown policy remains UNKNOWN. MOCK_DECISIONS and MOCK_REASONING identify synthetic profiles. Other model names have unknown provenance. No live measurements are claimed.

- Count predictions by current disposition. Explicit human CREATED plus MATCHED / all human CREATED, MATCHED and REJECTED is acceptance. REJECTED / the same denominator is rejection. Pending predictions and automatic creation are excluded.
- Count feedback records by type, including step-only feedback. For correction rates count distinct issues with WRONG_DEPARTMENT, WRONG_SEVERITY or either / distinct predictions with any explicit issue feedback. A prediction can appear in both individual numerators, once in the combined numerator. Repeated evaluations do not increase the denominator. Exclude hidden ticket links.
- Decisions and voluntary feedback are not independent accuracy labels. Operational changes are separate. [D-70 and D-71](ANALYSIS.md#reconciliation-matrix) remain in effect. There is no category or complaint-type accuracy estimate.

## Synthetic examples and checks

- One multilingual review with two tickets assigned to a staff member and department manager gives one review, two complaints and one backlog item per owner.
- Responses at 11 and 10 minutes in successive days against a 10-minute limit yield 0% then 100%, a gain of 100 percentage points.
- Three resolutions and two reopenings of one ticket yield two reopening events and a 1/1 distinct rate. Three ten-minute work intervals separated by two ten-minute closed intervals give 1,800 staff seconds and 3,000 total seconds.
- One automatic creation, one human creation, one match and one rejection give 2/3 human acceptance. Two severity corrections and one route correction on one evaluated issue give 1/1 combined correction.

Use the fresh backend project procedure in [isolated checks](INTEGRITY_TESTS.md#reporting-checks). The [calendar tests](../backend/tests/test_reporting_calendar.py), [operational scenarios](../backend/tests/test_reporting.py) and [analysis fixtures](../backend/tests/test_reporting_analysis.py) exercise V13-17. Use separate fresh projects for safeguards and history.

The service uses scoped SQL aggregates for current review status, attempts, steps, predictions and feedback. One scoped query per period streams review timestamps, source codes, statuses and outcome flags in batches of 100 for local grouping. Complaint projections use UUID pages of 100 with one version-bounded ledger read and at most one policy read per page. Both periods share replay. The synthetic query check covers 105 reviews and 105 tickets with 2,205 events plus a legacy fixture. Runtime still scales with visible history. A long single ledger, related review IDs for filters and output groups can consume memory. No production throughput claim follows from these tests. No evaluator, notification writer or external provider is invoked.
