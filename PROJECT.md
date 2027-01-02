# HotelScope

HotelScope helps hotel staff turn guest reviews into actionable complaints. A manager should be able to trace each complaint to the original review, see which department should handle it, and spot issues that recur across reviews.

## First working demo

1. A staff member enters a review manually and labels its source, such as Google, Booking.com or Tripadvisor. The source describes where the review came from. The demo has no live connection to those platforms.
2. Save the original review before analysis. Keep the text available if analysis fails.
3. Identify complaints and route clear cases using the [analysis policy](ARCHITECTURE.md#analysis-policy). One review can produce zero, one or several complaints.
4. Show hotel managers the original review, analysis status and linked complaints with department and severity. Keep unresolved work visible within each role's scope.

## Examples for acceptance tests

| Guest feedback | Expected outcome |
| --- | --- |
| “Everyone was helpful.” | Keep the review. Create no complaint. |
| “The AC stopped working.” | Route a clear single issue to maintenance. |
| “The room was spotless, but the shower leaks.” | Route the leak only. Praise is not a second complaint. |
| “The sheets were dirty and the AC was broken.” | Escalate for separation into housekeeping and maintenance complaints, both linked to the same review. |
| “It happened again.” | Avoid guessing a department. Preserve uncertainty if further analysis cannot resolve it. |

These examples describe intended behavior. The [demo taxonomy](docs/CATEGORIES.md) defines nine departments and 54 initial categories.

## Complaint management (confirmed scope)

Eligible employees work on individual complaints. HIGH and CRITICAL solutions need independent manager approval. Track this status separately from the review's AI analysis status. Each complaint stays linked to its original review.

For example, if one review reports dirty sheets and a broken AC unit, housekeeping can resolve the sheets complaint while the AC complaint remains In Progress.

## Scope after the first demo

Group similar complaints, highlight recurring issues and add sentiment analysis and summaries for managers. Keep separate guest reports traceable when grouping them. Live platform integrations, multi-hotel administration and model training are outside the first demo. Use synthetic examples in the public repository.

For the development workflow, see [AGENTS.md](AGENTS.md).

## Milestone 3.1 approved outcomes

The outcomes below define the intended workflows. The repository contains the [v1.2 baseline](docs/DATABASE.md#milestone-2-baseline), [v1.3 persistence](docs/DATABASE.md#v13-contract) and internal services for scoped reads, review intake, manual complaint creation, triage, assignment, department queues and [complaint lifecycle](docs/BUSINESS_LOGIC.md#complaint-lifecycle). Each developer verifies their own installed revision using [Migrations](README.md#migrations). Milestone 3.7 adds [SLA scoring](docs/SLA.md#reading-results) and [escalation](docs/NOTIFICATIONS.md#running-the-evaluator). Milestone 3.8 adds [internal notes](docs/BUSINESS_LOGIC.md#internal-notes), structured mentions and a [notification inbox](docs/NOTIFICATIONS.md#inbox). Milestone 3.9B adds [synthetic analysis, comparison and feedback](docs/ANALYSIS.md). Milestone 3.9C adds [authorized reporting](docs/REPORTING.md). Live AI remains planned.

- Active staff and department managers can own and claim work in their department. Include both in workload. Hotel managers supervise without owning tickets. Staff must own work before starting or submitting it. A department manager who entered a review without complaints may retrieve only its ID and analysis status through the current creator membership.
- Work may start unclassified. Before resolution or submission require department, severity and type. Category may be empty when none fits. An authorized manager must confirm or correct receptionist tickets, with manual triage always available. AI suggestions preserve their origin and cannot duplicate manual work.
- HIGH and CRITICAL require a different authorized user to approve or reject. Freeze pending work except authorized reads, discussion, decision and reasoned withdrawal by the submitter. Rejection and withdrawal resume work. Before planned assignee deactivation settle the pending submission by rejection or withdrawal. Block disabled actors immediately and flag frozen work for manager review.
- Only a hotel manager can reactivate a cancelled complaint, with a reason. Return it to OPEN without its former assignee, retain an active department, preserve severity, type and historical evidence. Distinguish this from reopening resolved work.
- Count staff time only in OPEN, IN_PROGRESS and REOPENED from original creation. Preserve first response, consumed time and breaches across cycles. Exclude cancelled intervals before the first response from response time too. Report approval duration and total closure time separately.
- Critical Improvement requires immediate manager alerts, a five-minute response and action within 24 hours. A timely permanent submission qualifies while pending. Rejection or withdrawal removes that credit unless other timely evidence qualifies. Interim mitigation needs a plan. The hotel manager must set an absolute deadline for approved permanent closure at interim action or for any unfinished case at 24 hours. Block approval if a required deadline is missing. Preserve late establishment and earlier breaches. Escalate missed actions. Keep outstanding obligations visible through reclassification, reopening and reactivation. Require a reasoned hotel-manager revision for any extension and report compliance separately.
- Preserve historical data, IDs, policy terms, deadlines and replay identities. Use UNKNOWN for legacy stay status and leave undocumented types and locations null.

## Milestone 3 plan

The first service test follows a receptionist recording two problems in a single visit. Housekeeping takes the linen issue and Maintenance takes the AC issue. Each team can work independently. Reception can check its receipt without seeing internal notes. A manager can follow both tickets back to the same review.

The first delivery covers service behavior with synthetic fixtures. Live AI, authentication, public routes and dashboards are later integration steps. The [workflow guide](docs/BUSINESS_LOGIC.md) defines the test cases and reporting requirements. See [permissions](docs/PERMISSIONS.md), [SLA targets](docs/SLA.md) and [notifications](docs/NOTIFICATIONS.md).

## Milestone 4.1 approved scope

The [authentication decision record](docs/AUTHENTICATION.md) defines the approved design. Milestones 4.2A and 4.2B deliver [database infrastructure and ORM mappings](docs/DATABASE.md#v14-database-infrastructure). Milestone 4.3 implements [internal password verification](docs/AUTHENTICATION.md#internal-credential-service). Milestone 4.4A implements [persistent session database functions](docs/AUTHENTICATION.md#session-database-interface). Milestone 4.4B adds [internal session services](docs/AUTHENTICATION.md#internal-session-service) for password login, restoration, renewal and logout. Milestone 4.5A exposes [login, identity and logout](docs/AUTHENTICATION.md#http-contract) through the same-origin browser proxy. Milestone 4.5B connects [authenticated sessions to internal business services](docs/AUTHENTICATION.md#business-transaction-authorization). Milestone 4.5C adds [authenticated password change](docs/AUTHENTICATION.md#authenticated-password-change) and requires fresh login on all devices. React supports sign-in, session restoration, viewing eligible hotels and current-device logout. The development-only dashboard preview uses synthetic data. Password management, code redemption and all-device logout screens remain planned. Milestone 4 will let staff sign in, see their own eligible hotels, manage their password and sign out on one or all devices. An account with no eligible hotel has no business access. The synthetic demonstration will cover all four roles without external email.

Milestone 4.6A adds [trusted global account creation, activation and password recovery](docs/AUTHENTICATION.md#trusted-account-operations). Milestone 4.6B adds [hotel and account administration](docs/AUTHENTICATION.md#hotel-and-account-administration). Trusted operators provision initial managers, recover hotels, verify referrals and handle suspension and reviewed reinstatement. Hotel managers administer only local memberships. Planned changes protect the last eligible manager. Emergency revocation remains available. Milestone 4.6C.1 lets employees [replace a compromised password while suspended](docs/AUTHENTICATION.md#suspended-credential-replacement). Operators review employment and reinstate separately. Only committed referrals count against the referral limit. The [delivery plan](docs/AUTHENTICATION.md#delivery-and-acceptance) keeps general business HTTP routes in Milestone 5. Real deployment requires a security review and approved retention policy.
