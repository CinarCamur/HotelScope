# Permissions for Milestone 3

Milestone 4.1 approves [identity and membership boundaries](AUTHENTICATION.md#identity-and-membership-lifecycle) for staged implementation. [Self-service password changes](AUTHENTICATION.md#authenticated-password-change) require a live session, CSRF and current password proof. They need no hotel membership and confer no global administrative authority. Trusted operators are outside the four hotel roles. The [last-manager check](AUTHENTICATION.md#changes-to-access) preserves the emergency exception. This matrix describes authority and does not imply that all administrative operations or HTTP routes exist.

[Approved outcomes](../PROJECT.md#milestone-31-approved-outcomes) override v1.2 where stated. This consolidated service matrix retains the [baseline privacy rules](DATABASE.md#authorization-and-privacy). The remaining operational defaults are proposed, including the explicit review items in the [decision register](BUSINESS_LOGIC.md#decision-register). Deny unlisted actions. All permissions require live ancestors and current active user, hotel, membership, role and applicable department. Check hotel scope before any disclosure.

“Team” means the complaint's current department matches the caller's active department in the same hotel. “Owner” additionally requires the caller's membership as assignee. A hotel manager has no membership department. Department managers, STAFF and receptionists require a department. Reception's intake team is not a grant to browse that team.

| Operation | HOTEL_MANAGER | DEPARTMENT_MANAGER | STAFF | RECEPTIONIST |
| --- | --- | --- | --- | --- |
| Read original review, siblings and full evidence | Hotel | No | No | No |
| Submit review, choose source and human stay status | Yes | Review only | No | Yes |
| Include manual intake complaints | Yes | No | No | Yes |
| Add later complaint to a review | Hotel | No | No | No |
| Read receipt or replay | Hotel within replay rules | Own review ID and status | No | Own receipt |
| Browse issues and authorized locations | Hotel | Team | Team | No |
| Route initially unassigned work | Hotel | No | No | Intake route only |
| Own or claim an unassigned ticket | No | Team | Team | No |
| Assign, unassign or reassign eligible members | Hotel | Team | No | No |
| Direct transfer with reason | Hotel | From team | No | No |
| Request transfer without changing ownership | Yes | Team | Team | No |
| Confirm or correct severity, type and category | Hotel | Team | No | No |
| Correct safe issue title and description | Hotel | No | No | No |
| Start work, resolve LOW/MEDIUM or submit HIGH/CRITICAL | Hotel | Team | Owner | No |
| Approve or reject current submission | Hotel | Team | No | No |
| Withdraw current submission with reason | Submitter | Team submitter | Owner submitter | No |
| Record interim action with plan | Hotel | Team with hotel manager deadline | Owner with hotel manager deadline | No |
| Establish or revise absolute final deadline | Hotel | No | No | No |
| Add notes and mention eligible readers | Hotel | Team | Team | No |
| Edit own visible note | Yes | Team | Team | No |
| Hide visible note | Hotel | Team author | Team author | No |
| Restore note or hide/restore review or complaint | Hotel | No | No | No |
| Cancel active work with code and reason | Hotel | Team | No | No |
| Reopen RESOLVED with reason | Hotel | Team | No | No |
| Reactivate CANCELLED with reason | Hotel | No | No | No |
| Administer memberships, departments, categories and SLA policies | Hotel | No | No | No |
| Configure hotel working language | Hotel | No | No | No |
| Manage global identities, recover hotel or read credentials | No | No | No | No |
| Retry or reconcile analysis and evaluate full results | Hotel | No | No | No |
| Evaluate linked prediction | Hotel | Safe team projection | No | No |
| Read or mark notifications | Own eligible | Own eligible | Own eligible | No ticket notices |
| [Manager reports](REPORTING.md) | Hotel, comparisons and AI | Team and roster only | No | No |

For initial response, later lookup and replay of a review-only submission, require the department manager's current membership to equal the creator membership. Return only the live review ID and analysis status. No original text, complaint list or additional fields.

## Workflow overrides

- Enforce the [state graph](BUSINESS_LOGIC.md#complaint-lifecycle) in addition to the matrix. Staff must first own the ticket to start, submit or resolve. Managers retain supervisory rights. Only active STAFF and DEPARTMENT_MANAGER in the routed department may be assignees. Include both in workload. No claim on an unrouted ticket.
- Require the current submission ID. Compare immutable user IDs through historical and acting memberships to forbid self-approval, even after a role change. The original submitter may withdraw only within current scope. Both approval and rejection require a different authorized user from the submitter. An unavailable independent approver leaves the submission pending for escalation. Never auto-approve. Block approval until any required absolute final deadline is recorded by a hotel manager, even if establishment is already late.
- Pending work permits authorized viewing, discussion and mentions, approval, rejection and reasoned withdrawal only. Prohibit transfers and transfer requests, ownership changes, classification or text edits, replacement solutions, cancellation and hiding to bypass the freeze. The required hotel-manager final deadline is separate SLA evidence and may be recorded while pending. It cannot change the proposal, status or assignee. Preserve active eligibility checks for all actions.
- Settle frozen assigned work by rejection or withdrawal before planned assignee deactivation or replacement. If an actor is disabled immediately, revoke access at once and surface frozen work for manager review. Do not silently change its owner. After rejection or withdrawal clear ineligible assignments atomically before resuming. After approval retain historical attribution on closed work. Block planned retirement of a department with frozen work. Hotel suspension still suppresses access. See [administrative locking](BUSINESS_LOGIC.md#transactions-and-races).

## Discussion access

The [note service](BUSINESS_LOGIC.md#internal-notes) implements the matrix above. HOTEL_MANAGER reads all live notes in the hotel and writes manager-only notes. DEPARTMENT_MANAGER and STAFF may add notes on current team complaints without being assigned. They see only notes written under a membership in that department. RECEPTIONIST has no discussion, mention or ticket inbox access.

- OPEN, IN_PROGRESS and REOPENED allow the matrix actions. PENDING_APPROVAL permits additions and author edits including mention changes, with hide and restore blocked. RESOLVED and CANCELLED discussions are read-only.
- Only the exact author membership may edit. That membership or a hotel manager may hide. Only a hotel manager may restore with live parents. Hiding records the acting membership and time. Restoration clears both deletion fields without redelivery.
- Historical author membership remains the source of department and attribution even after disablement. Replacement memberships receive only their own current reading rights. They inherit neither authorship nor inbox rows. Moving away hides prior team notes from the receiving department. Returning to the original department makes its live notes visible there again.
- A new mention must name another active reader of the note. Team authors may target their own team staff and department managers or hotel managers. Hotel managers can target only other hotel managers. Ineligible, unknown, duplicate and self targets produce a generic input failure. The service provides no membership directory. Unchanged links retain the original membership even after deactivation. Read access is always checked independently.

## Information boundaries

The [4.4A session interface](AUTHENTICATION.md#session-database-interface) gives only the authentication login access to session mutations and digest lookup. The business login can check a server-bound session UUID and user UUID through a boolean function. Existing restricted User fields and all hotel checks remain unchanged. An eligible account without memberships receives no hotel access. Operator credentials stay outside the runtime. [Account operations](AUTHENTICATION.md#trusted-account-operations) grant no hotel authority. The operator may create a pending global user, issue or replace codes and check a specific receipt. [Administration](AUTHENTICATION.md#hotel-and-account-administration) also gives the operator exclusive bootstrap, recovery, referral issuance, suspension and reviewed reinstatement. Only a current hotel manager may consume a referral, replace employment or close a local membership. Only the authentication service can redeem a code. The operator may [declare compromise and authorize private replacement](AUTHENTICATION.md#suspended-credential-replacement) against the current suspension. The employee alone chooses the new password. Replacement confers no access. Reinstatement still requires a separate operator review.

The [4.5A navigation response](AUTHENTICATION.md#implemented-request-examples) rechecks the session binding on the application connection and filters eligible memberships. It grants no authority to perform business operations.

The [4.4B service](AUTHENTICATION.md#internal-session-service) returns a request-scoped global identity. Its synchronous `current_user_id()` cannot establish ongoing validity. [Business services](AUTHENTICATION.md#business-transaction-authorization) validate the server-held pair in each attempt and recheck authority after locks. No caller-selected session reference, user, membership or role can establish authority.

Milestone 3.8.2 adds `cleanup_required` to [queues and details](BUSINESS_LOGIC.md#complaint-work-and-queues). It flags active or pending work with an ineligible owner or unavailable evidence for authorized managers. Staff always receive false. Pending work with contradictory evidence is frozen and has no actionable proposal reference. The flag derives from the current condition, so reading a notification cannot dismiss it. Managers must investigate the retained assignment and evidence before normal work can resume. No service rewrites immutable events or grants extra repair privileges.

Milestone 3.6 adds first response, final deadline, pending submission ID and a frozen-work flag to scoped queues and details. The flag identifies pending work with a disabled owner or no independent reviewer. Milestone 3.7 includes [SLA timing](SLA.md#reading-results) in the same hotel and team projections. These projections omit proposal text, interim measures, action plans, decision reasons, delivery recipients and historical memberships. Receptionist receipts remain unchanged. The internal periodic evaluator has no user-facing lookup or authority to change lifecycle evidence.

Department queues use structured department and category codes, classification, status, assignment and timing fields. Department details allow locations formatted as Room plus one letter or one to four digits with an optional uppercase letter, or Floor plus one or two digits. Other locations, review links and unrestricted issue text remain hotel-manager only. Department managers can see structured suggestions linked to their current tickets when the suggested department matches their own or is absent. Staff receive no suggestions.

- Reception can list active source choices and hotel department IDs and names. Allow review source, original statement, stay status and permitted v1.2 metadata and keys. Per item allow title, issue-specific description, key, optional active initial department and optional location. Reject category, severity, type, staff assignment, workflow fields and attempts to append to an existing review.
- For initial success, receipt lookup and matching replay, require current creator membership on the live review. Return only review ID, analysis status and IDs and current statuses of visible original intake complaints by that same membership. No text, location, later complaints, assignment, notes or model evidence. Preserve the deleted-target conflict rule for replay. A key alone never authorizes access.
- Department views expose only safe issue-specific fields and necessary location. Withhold unsafe text and unrelated guest identifiers for hotel-manager review. Exclude raw analysis, siblings, full timelines, duplicate targets outside scope and original review text. A department manager may see suggested fields only through an accessible linked issue. Unticketed suggestions and comparison remain hotel-manager only.
- Departmental note visibility additionally requires the author's historical membership department to match the current complaint department. Hotel-manager notes and former teams' notes remain hotel-manager only while those conditions hold. A transfer removes the former team's access immediately. Recheck author membership, current scope and parent visibility for edits. Set edited_at only on content edits. Hide and restore using [retention rules](DATABASE.md#visibility-and-retention).
- Validate mentions against the note itself. Neither a mention nor a notification grants access. Enforce current scope on previews, direct links, counts, exports, search, filtering and error messages. Never expose a cross-hotel or hidden record through conflict details. Apply authorization before aggregation.
- Keep trusted global operations separate from hotel services. Preserve restricted account loading and [database grants](DATABASE.md#runtime-access). Use synthetic data until retention, erasure and backup policy for real data is approved.
