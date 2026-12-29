# Milestone 3.9B analysis

This internal workflow implements the [two-layer policy](../ARCHITECTURE.md#analysis-policy) on the [v1.3 tables](DATABASE.md#claim-routing-and-recovery). No worker runs at startup. No real provider, API credentials, endpoint or scheduled delivery is installed.

## Synthetic demonstration

Use the [isolated Compose procedure](INTEGRITY_TESTS.md#analysis-checks). The fixture creates synthetic hotels and memberships. Only a trusted caller explicitly invoking [configure_synthetic_hotel](../backend/app/business/demo.py) with a selected synthetic hotel UUID and `synthetic=True` installs hotel configuration. There is no automatic development seed or database flag identifying synthetic hotels. Never invoke it against operational data.

The exclusive hotel lock serializes setup. It fills a missing working language with English, installs missing [catalog](CATEGORIES.md) keys and eight [typed target pairs](SLA.md), preserves legacy scope zero, edits and retirements, skips retired departments and returns conflicting label codes for review. A clean hotel gets nine departments and 54 categories. A retired policy is not silently replaced.

## Worker contract

Supply [AnalysisService](../backend/app/business/analysis.py) with a trusted [Provider and Policy](../backend/app/business/analysis_contracts.py). The provider implements `async analyze(request) -> dict`. Its only inputs are masked free text, layer, model and prompt identifiers, working language and scoped active codes. Do not pass user identity, location metadata, keys or ORM objects. The provider cannot submit commands. It can raise Refusal, timeout or fail. Disable provider-side retries.

For a single synthetic case after `submit_review` commits, an internal caller can use the following sequence.

```python
from app.business.analysis import AnalysisService
from app.business.analysis_contracts import Policy
from app.business.mock_analysis import MockProvider

worker = AnalysisService(MockProvider("multiple"), Policy())
job = await worker.claim(dict(hotel_id=hotel_id, review_id=receipt.review_id))
status = await worker.dispatch(job)
```

[MockProvider](../backend/app/business/mock_analysis.py) returns a fixed fixture chosen in trusted code. It does not interpret language, follow guest commands or evaluate correctness. Use a worker configured for the intended fixture. Scanning a batch applies the same fixture to each eligible review.

| Fixture | Expected behavior on a clean configured review |
| --- | --- |
| positive, single | One call, zero or one ticket |
| mixed, low | Reasoning isolates a shower leak |
| multiple, multilingual, reordered | Two individual predictions for linen and AC, with independent severity |
| duplicate, translation | Withhold the batch for comparison |
| ambiguous, conflict | Escalate and retain unresolved outcome |
| unknown, malformed, refusal, failure, timeout | Fail safely. Select fault_step 1 or 2 |
| delayed | Set delay_seconds to exercise actual bounded waiting |

### Routing matrix

Layer 1 accepts only Choice (code, confidence), Predicate (signal, optional probability of multiple issues) and Score (unit severity value or null). Exact decimals are compared before serialization. Send canonical decimal strings for precision. Pydantic rejects unexpected fields. The experimental mock profile uses 0.90 inclusive Choice, at most 0.20 for single and at least 0.80 for multiple. Quartile cuts map to LOW, MEDIUM, HIGH and CRITICAL. Supply a new version when changing a profile. These numbers are synthetic settings pending calibration.

| Validated signals | Action |
| --- | --- |
| Known department, sufficient confidence, single, consistent, usable severity | One templated prediction |
| Clear NO_COMPLAINT | Ignore severity, zero predictions |
| OTHER, MULTIPLE_ISSUES, low confidence, multiple or ambiguous signal, signal conflicts | Persist escalation evidence and prepare reasoning atomically. No Layer 1 prediction |
| Missing required measurement, invalid number, unknown code, refusal, malformed response or outage | Fail the active step and attempt |
| Reasoning ISSUES | Require a nonempty list with individual routes and severity. Check optional scoped category and type. Retain no confidence |
| Reasoning UNCERTAIN or uncertain translation | Zero or more pending predictions for a hotel manager |
| Reasoning NO_COMPLAINT | Empty issue list |

Reasoning uses bounded topic codes with English text templates for linen, AC, leak and Wi-Fi. GENERAL represents an unresolved topic. No provider prose reaches a ticket. Unknown or incompatible fields reject the entire response. Repeated or generic reasoning topics prevent automatic creation. Distinct topics can share a department. Titles, wording, positions and department equality never establish a match. Each issue gets a fresh opaque key only on the final step. The successful structured result records ordered keys, schema and policy versions, decision reasons and applicable measurements. Model and prompt identifiers are stored on each step. Provider transcripts and invented token counts are excluded.

### Ownership and state matrix

| Operation or outcome | Run | Review |
| --- | --- | --- |
| Committed intake | None | PENDING |
| Initial claim, eligible retry or manager restart | PROCESSING | PROCESSING |
| Escalation | PROCESSING with completed first step and active second step | PROCESSING |
| Clear, safe and no protected work | COMPLETED | COMPLETED |
| Clear but prior work, human decision, feedback, retired route/category or unsupported working language | COMPLETED | NEEDS_REVIEW |
| Uncertain or insufficiently distinct | NEEDS_REVIEW | NEEDS_REVIEW |
| Failed or recovered expiry | FAILED | FAILED |
| Human completion | Machine status and times preserved | COMPLETED |

Only the worker receiving a committed Dispatch may send that step. The trusted ownership handle stays inside the backend. Network waiting never spans a transaction. The callback checks live hotel and review, latest run, current active step, statuses, issued configuration and database time after locks. The final guarded update checks expiry again after writes. A stale delivery raises Conflict. A failed transaction rolls back all predictions, tickets, initial history, route details, notices and statuses. Only database transactions are retried on bounded transient database errors. Use the same result for redelivery while still owned.

Call `scan` with hotel_id and optional limit (default 25, maximum 100) to discover committed pending work, expire interrupted steps and dispatch eligible retries. Each pass handles each selected review at most once. Another pass can retry a recovered failure. Never resume an existing processing step. The mock profile allows 60 seconds per attempt, 10 per call capped by remaining time, a five-second delay and two consecutive retries for timeout, unavailability or expiry. The explicit `recover` and `retry` operations take hotel_id, review_id and expected_attempt. A hotel manager can call `manual(identity, data)` with those same fields on completed work or a nonretryable or exhausted failure. Only this deliberate restart resets the series. Unresolved comparison blocks restart.

## Reconciliation matrix

A hotel manager uses [compare and reconcile](../backend/app/business/reconciliation.py). Comparison includes original text, attempts, steps, predictions, human decisions, tickets including hidden ones, changes and feedback. Supply the expected latest attempt, comparison.versions (ticket IDs, update instants and latest event numbers), a reason and one reasoned disposition per pending issue. All decisions commit together under the hotel, review, run, step, issue and complaint locks. A competing decision or changed list requires a fresh comparison. Read the recorded decision after a lost response.

| Situation | Explicit action |
| --- | --- |
| Same work, including multiple predictions for one ticket | MATCHED to a live noncancelled same-review complaint, including resolved work |
| One prediction could describe several tickets | Manager selects one verified link or rejects the prediction with an explanation. Supply manual additions for genuinely missing splits |
| Genuinely new work | CREATED with explicit manual fields and a fresh manual key. Version 2 fingerprint includes the originating issue |
| False positive or duplicate | REJECTED with reason, no ticket link |
| Failed attempt or no candidates | Decide the review using valid existing work and optional manual additions |
| Cancelled or hidden work | Preserve for comparison. Exclude from valid work. Any restoration or reactivation is separate |

NO_COMPLAINT requires no accepted issues and no valid complaints. COMPLAINTS_CONFIRMED requires valid existing or new work. Existing ownership, lifecycle, classification, deadlines and historical origins are never changed by comparison. A later analysis must respect prior decisions even when all candidates were rejected.

**D-70 option B.** Only eligible automatic creation applies predicted department and severity. System attribution is null for the opening and initial route. Category and type remain suggestions. No typed policy or deadline exists until a manager selects applicable fields through [classification](BUSINESS_LOGIC.md#classification-and-analysis). Human creation can supply typed values immediately. Automatic creation conveys no human acceptance.

**D-71 option A.** [FeedbackService.record](../backend/app/business/feedback.py) follows the [v1.3 matrix](DATABASE.md#feedback-matrix). A hotel manager may target a successful step or an individual prediction. A department manager needs a currently visible complaint and its accessible linked prediction. The service resolves the step from the issue when omitted. Supplied targets must agree. Structured department and severity corrections must change the proposed value. Preserve attribution and model provenance through immutable links. Feedback never changes a ticket. Use separate authorized operational commands for corrections. Category and type suggestions and subsequent operational evidence remain available. Dedicated structured evaluation for these fields is deferred.

## Privacy and live integration

The mock operates in process. Masking replaces common synthetic email, numeric, phone and labeled identifier patterns with review-local placeholders. The original remains under scoped access. Repeated matches receive stable placeholders in both calls. This is not production anonymization. Names, addresses, unusual identifiers and multilingual variants can survive. Never send this data externally. No raw provider payloads or exception details belong in logs. Department views use the existing [safe projections](PERMISSIONS.md#information-boundaries).

Before live integration, approve retention and erasure, verify fail-closed redaction and working-language rendering, define actual model and prompt versions, validate provider schemas, capture available usage, calibrate routing and retry settings on labeled data, and verify latency, failure handling and delivery with the real adapter. Voluntary feedback is separate from representative evaluation. See [reporting](REPORTING.md#analysis-and-feedback) for execution counts and distinct prediction denominators.
