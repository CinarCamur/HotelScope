# HotelScope database design

## Session database infrastructure

Milestone 4.4A adds [revision d8b74f213ea6](../backend/alembic/versions/d8b74f213ea6_session_functions.py) above `c47f1a9e62bd`. The existing boolean cannot resolve a digest or write a session under the restricted roles. See the [function inventory and evidence contract](AUTHENTICATION.md#session-database-interface). The successor adds six auth-only definer functions and three private invoker helpers. That revision has 14 functions including the original trigger function. All table, column, index, trigger, constraint, enum and ORM definitions below are unchanged.

Milestone 4.4B uses this released revision for [internal sessions](AUTHENTICATION.md#internal-session-service). It adds no database objects or permissions. Authentication transactions use the existing restricted pool. Milestone 4.5B [checks the session and subject](AUTHENTICATION.md#business-transaction-authorization) with the existing boolean function on the restricted business connection. No additional privileges or schema changes are required.

The [upgrade procedure](../README.md#upgrade-to-v14) preserves the parent release phase. The new verifier uses an independent copy of the historical guard with the expanded routine allowlist and three complete catalog hashes for the same [archive representations](#logical-archive-equivalence). Both revisions retain their own release and recovery checks. Only a detached seed-only disposable database may downgrade. The reverse drops just the nine new functions with RESTRICT and rechecks the staged parent.

Milestone 4.5C adds [revision e2a19d3b745c](../backend/alembic/versions/e2a19d3b745c_password_change.py) immediately after the session revision. Its [password-change function](AUTHENTICATION.md#authenticated-password-change) brings the total to 15 functions and eleven released runtime executions. No tables, mappings, historical data or other runtime privileges change. The migration checks all three catalog representations, preserves release phase and permits only detached seed-only reversal.

Milestone 4.6A adds [revision f46a7c31b902](../backend/alembic/versions/f46a7c31b902_account_codes.py) after password change. Its [five routines](AUTHENTICATION.md#trusted-account-operations) bring the total to 20 functions with 15 runtime executions. The application gains no execution. The operator and authentication roles each gain two. No data, table, trigger, ORM, role or column privilege changes. Installation verifies the frozen parent, preserves staged or released rights and checks complete catalog signatures for all three representations. Detached seed-only reversal removes only these routines with RESTRICT.

Milestone 4.6B adds [revision ab62d509fc81](../backend/alembic/versions/ab62d509fc81_administration.py) after account codes. There are 32 routines and 23 released executions. [Restricted administration functions](AUTHENTICATION.md#restricted-administration-functions) add four private helpers, four operator calls, two business calls and two authentication calls. The existing operator receipt also recognizes administrative successes. No new tables, columns, logins or table grants. The event scope check additionally permits operator-attributed ENROLLMENT for a hotel referral or an individually reviewed membership with reason RESTORE. The existing scoped FK ties the membership to its hotel. Unscoped historical records stay valid. Restore cancels outstanding referrals by recording the original correlation ID without granting access. The migration preserves direct and archive representations of the scope check and supports detached seed-only reversal.

Milestone 4.6C.1 adds [revision b71c49e60ad2](../backend/alembic/versions/b71c49e60ad2_lifecycle.py) after administration. Head has 22 application tables, 271 columns, 13 unique and 17 other explicit indexes, five triggers and 40 routines with 26 released executions. The new nullable bigint `auth_events.lifecycle_order` and unique partial index on subject and order leave all previous rows untouched. The insert trigger numbers successful lifecycle events under the writer's existing subject lock. See [historical evidence and review rules](AUTHENTICATION.md#administrative-ordering). The token purpose check admits SUSPENDED_RESET. The [three new calls](AUTHENTICATION.md#restricted-administration-functions) are restricted to the operator (two) and authentication (one). Five new helpers including the trigger remain private. No new table, column access, role or business execution. Both release phases are preserved. Reversal requires detached, seed-only storage.

## v1.4 database infrastructure

Milestone 4.2A adds [revision c47f1a9e62bd](../backend/alembic/versions/c47f1a9e62bd_authentication.py) after v1.3. Check each installation separately. The [authentication contract](AUTHENTICATION.md#v14-database) owns the column dictionary and security requirements. See [setup and recovery](../README.md#upgrade-to-v14). Milestone 4.2B maps the full v1.4 schema. The original [4.3 credential service](AUTHENTICATION.md#internal-credential-service) used `auth_lookup` and `auth_rehash` as `hotelscope_auth`. Use the released lifecycle head for this checkout. Its versioned lookup returns the suspension count privately to the authentication service. Business authorization still uses the existing restricted user projection.

| Application inventory | v1.3 | v1.4 |
| --- | ---: | ---: |
| Tables | 19 | 22 |
| Columns (two generated) | 241 | 270 |
| Native enums | 13 | 13 |
| Primary keys | 19 | 22 |
| Foreign keys | 70 | 76 |
| Unique constraints | 27 | 29 |
| Named checks | 110 | 123 |
| Total named constraints | 226 | 250 |
| Explicit indexes (unique / other) | 11 / 12 | 12 / 17 |
| Application trigger / other functions | 0 / 0 | 1 / 4 |
| Application triggers | 0 | 4 |

Exclude Alembic metadata, constraint-backed indexes and internal FK triggers. The successor appends nullable `users.activated_at` with no default, adds nine session, eight token and eleven event columns, and changes no historical row. It creates no sequences, enum labels or seeded accounts.

The [authentication mappings](../backend/app/models/authentication.py) use client-generated UUIDs, explicit timezone-aware instants and 32-byte binary digests. No authentication column has a server default. [User](../backend/app/models/organization.py) defers activation alongside the existing restricted fields. Digest and activation access raises unless explicitly loaded. Session and token users, event subject and actor, hotel and the scoped membership are view-only relationships with implicit loads disabled. No business entity has a reverse authentication collection.

The [isolated tests](INTEGRITY_TESTS.md#authentication-migration-tests) require a clean Alembic check at head and verify catalog definitions separately. PostgreSQL enforces terminal transitions, first activation and append-only evidence even for writes that bypass ORM guards.

The migration compares a frozen catalog digest at both boundaries with `public, pg_temp` resolution and PostgreSQL interval rendering. It covers ordered visible columns, expressions, object ownership, table and column grants, enums, indexes, triggers and routine definitions. Schema, database, membership, execution and default privileges receive separate checks. The release step reuses this verifier as the object owner. PostgreSQL rendering or ACL representation can differ between builds. On drift compare the migration's `CATALOG` query against a clean disposable installation on the same PostgreSQL 17 build. Never bypass a mismatch.

### Logical archive equivalence

The v1.4 revision keeps its original DDL and direct-install signatures. Its verifier also accepts exactly one additional complete v1.3 catalog and two additional complete v1.4 catalogs. These represent a reloaded parent, a reloaded parent upgraded with fresh v1.4 DDL, and a fully reloaded v1.4 schema. The extra signatures were derived from clean PostgreSQL 17.12 migrations by reapplying PostgreSQL's own rendered CHECK and index definitions in a disposable transaction. No archive supplies a trusted signature. The [archive regressions](../backend/tests/migration_recovery.py) independently compare a reparsed clean source with each restored copy. Revision `b71c49e60ad2` freezes four complete representations. Restoring its own archive additionally reparses the `order_lifecycle` trigger condition with per-element array casts. The other three represent direct installation, upgrade from a restored v1.3 parent and upgrade from a restored v1.4 parent.

- PostgreSQL can render a cast of an array of varchar constants to text[] as casts on each array element. Labels, order, operators and types are retained. This affects `ck_complaint_history_decision`, `ck_notifications_source_shape`, the `uq_notice_event` predicate, and six v1.4 checks covering event attribution, outcome, reason, scope, session revocation and token purpose.
- In `ck_reviews_rating_range` the two rating-scale bounds can be grouped together or flattened within the same conjunction. The comparisons and bounds are unchanged.
- Only for `users`, `auth_sessions`, `auth_tokens` and `auth_events`, a null relation ACL is expanded to PostgreSQL's default owner ACL using `acldefault('r', relowner)`. This matches the explicit owner-only entries on direct installs. Every explicit ACL, grantor, grantee, privilege, grant option and column ACL is retained in verification. Functions, triggers, owners and all other expression text remain covered. There is no general cast removal or acceptance of arbitrary combinations.

A new database has its own database ACL. [Recovery](../README.md#logical-recovery-for-v13-and-v14) revokes PUBLIC CONNECT and TEMP before loading the archive, then grants CONNECT directly to the four logins under the database owner. The restored schema must have an approved owner and the exact phase-specific grants. Verify on the same PostgreSQL build before rollout. A restored historical database is eligible for this successor only under the listed representations. Earlier revisions retain their original, stricter guards.

The remainder preserves the historical v1.3 and v1.2 contracts. Their role, inventory and downgrade rules apply at those revisions.

## v1.3 contract

The [v1.3 migration](../backend/alembic/versions/b83c29e41f06_database_v13.py) and ORM models implement the persistence delta for the [approved product outcomes](../PROJECT.md#milestone-31-approved-outcomes). The v1.3 revision is `b83c29e41f06`, following `a137d82f0c49`. Use the [migration instructions](../README.md#migrations) to check an individual installation. Internal services include scoped reads, [manual intake](BUSINESS_LOGIC.md#intake-and-replay), triage, ownership and [complaint lifecycle](BUSINESS_LOGIC.md#complaint-lifecycle).

Read this as an exact delta against the preserved [Milestone 2 baseline](#milestone-2-baseline). Inherit every unmentioned [column](#column-dictionary), type, key, check, index, default, seed, grant and backend guarantee. For v1.3 use the [workflow and transition graph](BUSINESS_LOGIC.md#complaint-lifecycle), [permissions](PERMISSIONS.md), [clocks](SLA.md), [notifications](NOTIFICATIONS.md) and [catalog](CATEGORIES.md) in place of conflicting baseline rules. “DB” denotes PostgreSQL enforcement. “Service” denotes application enforcement, including all actor authority and cross-row workflow semantics.

### Target inventory

| Objects | v1.2 | v1.3 | Delta |
| --- | ---: | ---: | ---: |
| Application tables | 17 | 19 | +2 |
| Columns including stored generated columns | 201 | 241 | +40 |
| Native enum types | 10 | 13 | +3 |
| Primary keys | 17 | 19 | +2 |
| Foreign keys | 57 | 70 | +13 |
| Unique constraints | 23 | 27 | +4 |
| Named CHECKs | 93 | 110 | +17 |
| Total named constraints | 190 | 226 | +36 |
| Explicit indexes, unique / other | 6 / 11 | 11 / 12 | +5 / +1 |

Counts exclude Alembic metadata and indexes backing constraints. The migration and isolated tests verify the target inventory. Ten unchanged tables are users, roles, hotel_memberships, departments, review_sources, complaint_categories, complaint_assignment_history, analysis_runs, analysis_steps and ai_feedback. Four global roles and seven sources remain unchanged.

### Relationship changes

These panels extend the [baseline relationship map](#relationship-map). The scoped key list below is authoritative. Each added table also belongs to one hotel. Dashed links denote optional associations.

```mermaid
erDiagram
    hotels ||--o{ sla_policies : versions
    reviews ||--o{ complaints : contains
    sla_policies |o..o{ complaints : assesses
    complaint_categories |o..o{ analysis_issues : suggested
    analysis_issues |o..o{ complaint_history : informs
    complaints ||--o{ complaint_history : orders
    complaints |o..o{ complaint_history : duplicate_original
    departments |o..o{ complaint_history : requested_route
    complaint_history |o..o| complaint_history : submission_decision
    complaint_history ||--o| complaint_assignment_history : details
    hotel_memberships |o..o{ complaint_history : acts
```

```mermaid
erDiagram
    hotels ||--o{ complaint_mentions : scopes
    hotels ||--o{ notifications : scopes
    complaints ||--o{ complaint_comments : discussion
    complaint_comments ||--o{ complaint_mentions : names
    hotel_memberships ||--o{ complaint_mentions : mentioned
    hotel_memberships ||--o{ notifications : receives
    complaints ||--o{ notifications : destination
    complaint_history |o..o{ notifications : event_or_assessment
    complaint_mentions |o..o| notifications : mention_alert
```

### Types and column dictionary delta

**DB.** Preserve the [ten original definitions](#postgresql-enum-types) and their label order. Append labels in listed order. Register each native type once in SQLAlchemy metadata. Preserve uppercase codes. No additional analysis layer or severity.

| Type | Change and ordered labels |
| --- | --- |
| complaint_status | Append PENDING_APPROVAL |
| complaint_event_type | Append CLASSIFIED, ACTION_PLAN, FINAL_DEADLINE, TRANSFER_REQUEST |
| stay_status | New CURRENT, PAST, UNKNOWN |
| complaint_type | New OPERATIONAL, IMPROVEMENT |
| cancellation_code | New DUPLICATE, INVALID, AI_MISCLASSIFICATION, GUEST_WITHDRAWN, OTHER |

Append columns in listed order after existing physical columns. For each new table the dictionary lists every column in physical order. `!` means NOT NULL, `?` nullable. No default unless shown. UUID PKs on new tables use application UUID v4, no server default. Bind aware UTC instants after locks. Use existing timestamp guards. Text lengths count characters. No physical deletes or cascades.

| Table (target width) | Column | PostgreSQL type | Presence and source |
| --- | --- | --- | --- |
| hotels (12) | working_language | varchar(35) | ? explicit supported language tag, en for demo fixtures |
| reviews (17) | stay_status | stay_status | ! default UNKNOWN, immutable human intake |
| complaints (30) | complaint_type | complaint_type | ? manager classification |
| complaints | location | varchar(120) | ? immutable intake context |
| complaints | manual_request_version | smallint | ? immutable, manual 1 or 2 only |
| complaints | policy_scope | smallint | ! generated stored as defined below |
| sla_policies (10) | complaint_type | complaint_type | ? immutable, null reserved for legacy terms |
| sla_policies | policy_scope | smallint | ! generated stored as defined below |
| analysis_issues (17) | predicted_category_id | uuid | ? immutable candidate |
| analysis_issues | predicted_type | complaint_type | ? immutable candidate |
| complaint_comments (10) | edited_at | timestamptz | ? last content edit |
| complaint_history (24) | evidence_version | smallint | ! default 2, legacy 1 |
| complaint_history | submitted_solution | text | ? pending proposal |
| complaint_history | submission_event_id | uuid | ? decision source |
| complaint_history | decision | varchar(8) | ? APPROVE, REJECT or WITHDRAW |
| complaint_history | cancellation_code | cancellation_code | ? structured cancellation |
| complaint_history | duplicate_of_id | uuid | ? original complaint |
| complaint_history | interim_measure | text | ? interim intervention |
| complaint_history | action_plan | text | ? permanent follow-up |
| complaint_history | final_due_at | timestamptz | ? absolute approval target |
| complaint_history | requested_department_id | uuid | ? advisory transfer |
| complaint_history | classification_issue_id | uuid | ? linked prediction used at confirmation |
| complaint_mentions (7) | id | uuid | ! PK |
| complaint_mentions | hotel_id | uuid | ! |
| complaint_mentions | complaint_id | uuid | ! |
| complaint_mentions | comment_id | uuid | ! |
| complaint_mentions | mentioned_membership_id | uuid | ! |
| complaint_mentions | created_at | timestamptz | ! |
| complaint_mentions | removed_at | timestamptz | ? set once by service |
| notifications (11) | id | uuid | ! PK |
| notifications | hotel_id | uuid | ! |
| notifications | recipient_membership_id | uuid | ! |
| notifications | complaint_id | uuid | ! |
| notifications | kind | varchar(32) | ! constrained code |
| notifications | history_event_id | uuid | ? event or assessment |
| notifications | mention_id | uuid | ? mention source |
| notifications | clock | varchar(16) | ? STAFF_RESOLUTION |
| notifications | threshold | smallint | ? percentage |
| notifications | created_at | timestamptz | ! |
| notifications | read_at | timestamptz | ? first authorized read |

Both policy_scope columns use the same stored expression `CASE WHEN complaint_type IS NULL THEN 0 WHEN complaint_type = 'OPERATIONAL' THEN 1 ELSE 2 END` cast to smallint. The only other allowed non-null label is IMPROVEMENT. Scope 0 is a compatibility key, never a business classification. Review this expression before expanding the enum. An ordinary nullable type in a MATCH SIMPLE FK would skip validation of a measured legacy complaint. The generated key enforces typed and legacy references with one FK. Do not supply generated values in writes.

### Composite keys

**DB.** H = hotel_id, C = complaint_id, D = department_id. Keep MATCH SIMPLE, RESTRICT on physical delete and NO ACTION on update. Use the existing naming convention, name checks with the suffixes below, and keep identifiers within 63 characters. New PKs are `(id)`. All target tuples below are ordered.

- Replace sla_policies UNIQUE `(H, severity, id)` with `(H, policy_scope, severity, id)`. Replace complaints `(H, severity, sla_policy_id)` FK with `(H, policy_scope, severity, sla_policy_id)` to that tuple. Preserve the existing SLA presence and ordering check. When measured, severity is mandatory and scope is non-null, including legacy scope. The service forbids creating new measured null-type work.
- Add UNIQUE `(H, C, id)` on complaint_history, complaint_comments and analysis_issues. The last target allows provenance only for a prediction linked to the same complaint. Add UNIQUE `(H, C, mentioned_membership_id, id)` on complaint_mentions.

| Child | New FK tuple | Target |
| --- | --- | --- |
| analysis_issues | H, predicted_department_id, predicted_category_id | complaint_categories (H, D, id) |
| complaint_history | H, C, submission_event_id | complaint_history (H, C, id) |
| complaint_history | H, duplicate_of_id | complaints (H, id) |
| complaint_history | H, requested_department_id | departments (H, id) |
| complaint_history | H, C, classification_issue_id | analysis_issues (H, C, id) |
| complaint_mentions | H | hotels (id) |
| complaint_mentions | H, C, comment_id | complaint_comments (H, C, id) |
| complaint_mentions | H, mentioned_membership_id | hotel_memberships (H, id) |
| notifications | H | hotels (id) |
| notifications | H, C | complaints (H, id) |
| notifications | H, recipient_membership_id | hotel_memberships (H, id) |
| notifications | H, C, history_event_id | complaint_history (H, C, id) |
| notifications | H, C, recipient_membership_id, mention_id | complaint_mentions (H, C, mentioned_membership_id, id) |

### Row integrity delta

**DB.** Each named row is one added CHECK. Require explicit presence in all mandatory branches. Every conditional below must resolve to true or false even for SQL null. Use the [baseline nonblank test](#row-checks). Preserve independent department FKs alongside nullable category references.

| Table | Suffix | Rule |
| --- | --- | --- |
| hotels | working_language_nonblank | Null or nonblank |
| complaints | location_nonblank | Null or nonblank |
| complaints | request_version | When created_by is null version must be null, otherwise present and in (1, 2). Keep existing creator/key/hash check |
| sla_policies | critical_improvement | For IMPROVEMENT and CRITICAL require response_time_minutes = 5 and resolution_time_minutes = 1440. Legacy null type exempt |
| analysis_issues | category_department | predicted_category_id requires predicted_department_id |
| complaint_comments | edit_time | edited_at null or created_at ≤ edited_at ≤ updated_at |
| complaint_mentions | removal_time | removed_at null or removed_at ≥ created_at |
| notifications | read_time | read_at null or read_at ≥ created_at |
| notifications | source_shape | Exactly one allowed [source shape](#notification-storage) |

### History evidence

**DB.** Retain unique ordering, actor exceptions, nonblank tests, JSON correction shape and the assignment detail key. Replace three existing complaint_history checks in place:

1. `transition` keeps event 1 as null → OPEN STATUS only. For later STATUS require both statuses and exactly a [listed edge](BUSINESS_LOGIC.md#complaint-lifecycle). Version 1 uses the original seven edges. Version 2 adds IN_PROGRESS → PENDING_APPROVAL, PENDING_APPROVAL → RESOLVED or IN_PROGRESS and CANCELLED → OPEN. Other events require both statuses null. Rejection and withdrawal share an edge.
2. `reason_required` retains existing reasons for all non-status events and cancellation. Version 2 additionally requires reason for reopening, reactivation, rejection and withdrawal.
3. `resolution_note` keeps the field forbidden outside STATUS to RESOLVED. Version 2 requires it on every such resolution. Version 1 retains optional text. Keep the current complaints resolution snapshot check, including its legacy allowance. The service copies the accepted solution into both snapshot and resolving event.

Add exactly eight complaint_history checks. In each row require listed evidence only on the indicated event and SQL null for those fields everywhere else. The distinction between a null status and a nonmatching transition must be explicit.

| Suffix | Exact rule |
| --- | --- |
| version | evidence_version in (1, 2). Version 1 permits only original event types and nulls in every new optional field |
| submission | STATUS entering PENDING_APPROVAL requires present nonblank submitted_solution |
| decision | STATUS leaving PENDING_APPROVAL requires submission_event_id present and different from id, plus present decision APPROVE for RESOLVED, REJECT or WITHDRAW for IN_PROGRESS |
| cancellation | Version 2 STATUS to CANCELLED requires cancellation_code. Require duplicate_of_id present and different from C exactly for DUPLICATE. All other rows forbid duplicate_of_id |
| classification | classification_issue_id may be non-null only on CLASSIFIED. Manual confirmation permits null |
| request | TRANSFER_REQUEST requires requested_department_id |
| action | ACTION_PLAN requires both interim_measure and action_plan present and nonblank |
| deadline | FINAL_DEADLINE requires final_due_at present and strictly later than this event's created_at |

**Service.** Lock the complaint under its review, verify the last event number, assign consecutive numbers and use a common post-lock instant. Require exactly one assignment detail per assignment event. The transition CHECK cannot inspect prior rows, manager identity, classification, severity, current submission or content agreement. Pair the current undecided submission with one decision, record actor and time for each, compare stable user IDs, verify reason and copy approved text. Never lock append-only evidence using UPDATE privileges. Serialize via the complaint.

CLASSIFIED records a manager's reasoned confirmation even when no field changes. Link to a same-ticket decided issue when used. Reconstruct confirmed values from current snapshot and ordered corrections and assignment details. Extend [correction keys](#complaint-changes) with `complaint_type` only. Reassessment includes both severity and type plus the entire old and new policy/deadline trio, even for nulls. Derive scope from type. Keep immutable location outside correction payloads. Use separate events for routing, clearing category, classification and deadline changes. Each FINAL_DEADLINE includes a reason. A required but missing deadline blocks approval even after the 24-hour boundary. Its predecessor in the sequence supplies the prior target. No change overwrites earlier evidence. Enforce [Critical Improvement rules](SLA.md#critical-improvement) even while the proposal itself is frozen.

### Notification storage

**DB.** `source_shape` permits exactly these branches:

| kind | Required | Forbidden |
| --- | --- | --- |
| MENTION | mention_id | history_event_id, clock, threshold |
| THRESHOLD | history_event_id, clock = STAFF_RESOLUTION, threshold in (75, 90, 100, 150), all present | mention_id |
| ASSIGNED, ROUTED, TRANSFER_REQUESTED, SUBMITTED, APPROVED, REJECTED, WITHDRAWN, REOPENED, REACTIVATED, CRITICAL, IMPROVEMENT, FROZEN, ACTION_MISSED, DEADLINE_REQUIRED, FINAL_MISSED | history_event_id | mention_id, clock, threshold |

**Service.** Verify source kind, assessment, membership eligibility, current note access, thresholds and [delivery identity](NOTIFICATIONS.md#delivery-identity). Only a recipient's first authorized read sets read_at. Only actual removal sets removed_at. Scope FKs and column privileges cannot enforce these end-user rules.

### Index delta

**DB.** Keep the other 16 [baseline indexes](#query-indexes), including the five other unique expression or partial indexes. Replace uq_policy_active and add the remaining six B-tree indexes below. All keys ascend unless marked DESC. Keep the existing due_at index for assessed targets. It cannot by itself identify overdue work after pauses.

| Name | Table | Unique | Ordered keys | Predicate |
| --- | --- | --- | --- | --- |
| uq_policy_active | sla_policies | Yes | H, policy_scope, severity | is_active |
| uq_history_decision | complaint_history | Yes | submission_event_id | submission_event_id IS NOT NULL |
| uq_mention_active | complaint_mentions | Yes | comment_id, mentioned_membership_id | removed_at IS NULL |
| uq_notice_event | notifications | Yes | H, recipient_membership_id, kind, history_event_id | kind NOT IN ('MENTION', 'THRESHOLD') |
| uq_notice_mention | notifications | Yes | H, recipient_membership_id, mention_id | kind = 'MENTION' |
| uq_notice_threshold | notifications | Yes | H, C, recipient_membership_id, history_event_id, clock, threshold | kind = 'THRESHOLD' |
| ix_notice_inbox | notifications | No | H, recipient_membership_id, created_at DESC, id DESC | None |

### Runtime access

**DB.** Use the [shipped grant list](../backend/alembic/versions/a137d82f0c49_initial_schema.py#L1323-L1403) as the exact allowlist, with only these changes. Existing table SELECT and INSERT grants cover added columns except the explicit exception below. PostgreSQL computes stored generated fields. Explicitly omit them in writes. Revoke default access to new tables and types from PUBLIC and hotelscope_app before distributing the following privileges. Preserve existing type restrictions when replacing types.

| Object | Change for hotelscope_app |
| --- | --- |
| hotels | Add UPDATE (working_language) |
| complaints | Add UPDATE (complaint_type). No location, scope or fingerprint updates |
| complaint_comments | Add UPDATE (edited_at) |
| complaint_history | Keep SELECT. Replace table INSERT with column INSERT on every column except evidence_version. The runtime role cannot write version 1. No UPDATE |
| complaint_mentions | SELECT, INSERT, UPDATE (removed_at) |
| notifications | SELECT, INSERT, UPDATE (read_at) |

No additional UPDATE for reviews, policies, predictions or other history. Keep user-column restrictions, immutable prediction fields and history append-only. Service writes manual version 2 for every new manual ticket and requires non-null type for every new policy. These are service restrictions on inserts, not additional DB checks against historical rows. Keep migration metadata private and the migrator as owner. No runtime DDL, DELETE, TRUNCATE, grant options, extra database login or provisioner changes.

### Migration and compatibility

**Upgrade.** Never edit `a137d82f0c49`. Require approval, backup and a paused writer window for a successor migration. Use synchronous Alembic in the provisioned public schema under the migrator with the same role guard as v1.2. Check current head, object owners, expected constraints, grants, dependent objects and data shapes first. Fail safely on unexpected dependencies. Test on disposable databases.

1. Use transactional type replacement for the two extended enums on this small installation. Inventory and remove dependent checks and the complaints status default before conversion. Rename old types, create final named types with full ordered labels, convert complaints.status, complaint_history.previous_status, new_status and event_type via text, restore OPEN default, dependent checks and affected indexes, verify no dependencies and drop old types last. Do not add a label then use it before commit. Preserve all original labels exactly. Create the three new enums once. Never edit system catalogs.
2. Append columns as listed, staging nullability where backfill requires it. Backfill existing reviews with UNKNOWN, existing history with evidence_version 1 and existing human complaints with manual_request_version 1. Set final history default 2. Keep automatic versions null. Leave existing locations, undocumented types, predicted fields, language configuration and unknown edit instants null. Configure language explicitly before generating issue text. Do not rewrite original review language, timestamps, hashes, IDs, history or human decisions. Preserve soft-deleted records and key reservations.
3. Leave all v1.2 policies, active flags, severity and minute values intact with null complaint_type and generated scope 0. Preserve each complaint's policy ID and both absolute due times. Build the new policy unique target before switching the FK, then remove obsolete targets. Replace active uniqueness in the same transaction. Scope 0 may coexist with the eight typed combinations. Exclude scope 0 from new selection and new configuration. Do not automatically clone, retag or change legacy terms. A manager explicitly provisions typed policies for future work. Existing cases move only on reasoned reassessment. Legacy measured work remains measured under its original budget until then.
4. Add new scoped targets before references. Ensure analysis_issues exists before adding classification provenance. Add complaint_mentions before notifications. Install checks, partial indexes, sequence protections and grants. Validate all constraints, comparison counts and historical values before commit. No mass synthesis of classifications, approval evidence, alerts or hotel-specific seeds. Use [versioned replay](BUSINESS_LOGIC.md#intake-and-replay) for existing requests.
5. Register models with Base.metadata before loading Alembic metadata. Mirror physical append order, generated fields, native types, named constraints, scoped view-only joins and enum order. Compare fresh and populated upgrades. Verify Alembic check, independent grants, ORM mappings and actual PostgreSQL definitions, including generated expressions and sorting. Keep application migration separate from startup. A failed transaction leaves v1.2 intact.

**Guarded downgrade.** Preflight under the same writer exclusion before any change. Support an exact reverse only for a compatible disposable installation. Conservatively refuse if any application data exists outside the four original roles and seven original sources, if seeds differ, if dependencies are unknown or if inspection is incomplete. This includes all new notifications, mentions, versioned requests, typed policies, history and statuses. Raise a clear error and leave the revision untouched. Never coerce PENDING_APPROVAL, delete evidence, discard one of two policies or silently lose a configured language. Use a forward repair or separately approved backup recovery for populated systems.

On an eligible empty installation remove new referencing tables in reverse order, remove dependent FKs, checks, indexes and generated columns before their inputs, restore original unique targets before old FKs, recreate the two original enum definitions and convert all dependent columns with defaults and checks restored, drop only unused new types, and restore the exact original grants. Compare catalog and reinstall on disposable storage. Never call the destructive initial downgrade as part of this reversal.

**Guard scope.** Use a dedicated provisioned PostgreSQL 17 database with the migrator as object owner and public as the current schema. The migration fixes the transaction search path to `public, pg_temp`. Both logins need effective CONNECT and neither may have database CREATE. The application may not have TEMPORARY. Provisioning revokes PUBLIC temporary access. Keep both logins outside role memberships in either direction. Ordinary foreign keys must have all four internal triggers enabled for application writes (origin or always).

**Catalog compatibility.** The migration compares per-table signatures of PostgreSQL-rendered definitions. The [isolated suites](INTEGRITY_TESTS.md) were exercised on PostgreSQL 17.12. A different server build could render equivalent expressions differently. On a mismatch, reproduce the same revision on a clean disposable instance of the same version and compare the definitions using the migration's `DEFINITION_SQL` and preflight settings. Investigate the difference before retrying. Never replace expected signatures from an unverified installation.

**Historical seed timestamps.** Downgrade checks fixed identities, lookup values, finite uniform creation instants within each seed group, matching source timestamps and role creation no later than source creation. A coordinated change that preserves those relationships cannot be distinguished from the original instants without a trusted historical baseline. The isolated tests compare actual before and after values captured within the same run.

### Verification boundary

Keep the original [32 acceptance scenarios](#acceptance-tests-for-implementation) with v1.3 supersessions for eligibility, pending workflow, cancellation, reassessment and grants. Retain the [isolated fixture safeguards](INTEGRITY_TESTS.md#execution-and-isolation). Extend inventory assertions for the new tables, changed nullability, generated attributes, enum order, index sorting, column-level history INSERT and scoped provenance. Track [service and migration acceptance cases](BUSINESS_LOGIC.md#acceptance-scenarios). The isolated suites cover schema and migration behavior. Remaining service scenarios are planned. The baseline below remains a record of v1.2.

## Milestone 2 baseline

**Milestone 2 · v1.2 · Approved schema contract**

PostgreSQL 17 · SQLAlchemy 2 · Alembic · 17 application tables

A review preserves guest input. An analysis run records one attempt, a step records one model call and an issue records one prediction. A complaint is a staff-managed problem. A review can yield zero, one or several independently actionable complaints.

## v1.1 to v1.2 changelog

- Receptionists can submit a review and manual complaints together, choose initial departments in their hotel and check their own receipts. Analysis of these reviews requires manager comparison before any new tickets.
- Added hotel-scoped manual complaint keys, immutable request fingerprints and an intake marker. Replaying a submission compares the original items independently of later staff edits.
- Use one wall-clock instant for both creation and update on insert. Enforce timestamp ordering on all tables with both fields.

## v1.0 to v1.1 changelog

- Added `analysis_issues` for individual predictions, including rejected issues and matches to old tickets. Moved generated-ticket provenance out of `complaints`. Added separate human decisions to runs.
- Expanded `complaint_status_history` into `complaint_history`. Status, assignment, correction and visibility events share one sequence. `complaint_assignment_history` holds the typed details of assignment events.
- Required manual intake identity and request keys. Defined access to mixed reviews, membership changes, soft deletion, restoration and preservation of historical decisions.
- Specified transaction ownership, bounded recovery, SLA reassessment, database checks, ORM mapping, migration order and acceptance tests. No automatic purging in the demo.

## Scope and reading guide

Follow the [project brief](../PROJECT.md), [analysis policy](../ARCHITECTURE.md#analysis-policy), [contributor instructions](../AGENTS.md) and [development setup](../README.md).

- **Implemented persistence.** The [SQLAlchemy models](../backend/app/models/__init__.py) and [initial revision](../backend/alembic/versions/a137d82f0c49_initial_schema.py) implement the tables, types, constraints, indexes, lookup seeds and runtime grants. Install the revision explicitly using [Migrations](../README.md#migrations).
- **Verification.** The [isolated suite](INTEGRITY_TESTS.md#acceptance-scenario-boundaries) checks the installed schema, privileges and representative writes on PostgreSQL 17. The acceptance list below includes future work. Record actual runs separately.
- **Future services.** Authorization, intake replay, model dispatch, reconciliation and complaint transactions describe the required backend behavior. The current HTTP API exposes health and [five authentication routes](AUTHENTICATION.md#http-contract).

The first demo uses manual entry at one hotel. Hotel-scoped references prepare for multiple properties. Staff administration, feedback, assignment and SLA screens can ship separately. Live imports, multi-hotel administration, grouping, sentiment, summaries and training remain outside the demo.

- [Relationship map](#relationship-map)
- [Column dictionary](#column-dictionary)
- [Database constraints](#database-constraints)
- [Authorization and privacy](#authorization-and-privacy)
- [Transactional workflows](#transactional-workflows)
- [Visibility and retention](#visibility-and-retention)
- [Indexes and mapping](#indexes-and-mapping)
- [Migration and verification](#migration-and-verification)

**DB** means a PostgreSQL type, constraint, index or privilege. **Backend** means validation, authorization or a transaction protocol enforced by the service. FKs establish identity and scope. They cannot establish authority, active status or the meaning of model output.

## Relationship map

Read from parent to child. The left marker describes whether the child requires that parent. Panels overlap. The [scope matrix](#scope-matrix) includes repeated hotel keys and actor references omitted for readability. Physical FKs permit an empty history. The creation transaction always inserts the first OPEN event.

### Staff and hotel boundaries

```mermaid
erDiagram
    hotels ||--o{ departments : organizes
    hotels ||--o{ hotel_memberships : hosts
    users ||--o{ hotel_memberships : holds
    roles ||--o{ hotel_memberships : defines
    departments |o..o{ hotel_memberships : scopes
    hotels ||--o{ sla_policies : sets
    departments ||--o{ complaint_categories : defines
```

### From guest text to resolution

```mermaid
erDiagram
    hotels ||--o{ reviews : receives
    review_sources ||--o{ reviews : identifies
    hotel_memberships ||--o{ reviews : enters
    reviews ||--o{ complaints : yields
    departments |o..o{ complaints : handles
    complaint_categories |o..o{ complaints : classifies
    hotel_memberships |o..o{ complaints : creates
    hotel_memberships |o..o{ complaints : assigned_to
    sla_policies |o..o{ complaints : governs
    complaints ||--o{ complaint_history : records
    complaint_history ||--o| complaint_assignment_history : details
    departments |o..o{ complaint_assignment_history : previous
    departments |o..o{ complaint_assignment_history : next
    hotel_memberships |o..o{ complaint_assignment_history : previous_assignee
    hotel_memberships |o..o{ complaint_assignment_history : next_assignee
    complaints ||--o{ complaint_comments : contains
    hotel_memberships ||--o{ complaint_comments : writes
```

### Analysis and human decisions

```mermaid
erDiagram
    reviews ||--o{ analysis_runs : undergoes
    reviews ||--o{ analysis_steps : scopes
    reviews ||--o{ analysis_issues : scopes
    reviews ||--o{ ai_feedback : scopes
    analysis_runs ||--o{ analysis_steps : contains
    analysis_steps ||--o{ analysis_issues : predicts
    departments |o..o{ analysis_issues : proposed
    complaints |o..o{ analysis_issues : reconciles
    analysis_steps ||--o{ ai_feedback : receives
    analysis_issues |o..o{ ai_feedback : targets
    complaints |o..o{ ai_feedback : concerns
    departments |o..o{ ai_feedback : corrected
    hotel_memberships ||--o{ ai_feedback : submits
```

One step can yield several issues. An issue can identify at most one complaint. A complaint can have at most one CREATED origin and many MATCHED predictions. A manually entered complaint may have no predictions at all.

## Column dictionary

**DB** — `yes` means NOT NULL. Optional means nullable. FK entries name the target table. Use the complete key in the [scope matrix](#scope-matrix). Defaults listed here are server defaults unless marked Python. “Bound” means the writer supplies a value with no independent column default. All foreign keys use RESTRICT on physical deletion and NO ACTION on key updates.

**Backend** — Generate UUID v4 identifiers with Python `uuid.uuid4` per insert. Assignment details reuse their event UUID. Use timezone-aware UTC instants and display in the hotel's IANA time zone. Timestamps describe time, never event order.

### Creation and update timestamps

- **Backend** — For every row with both timestamps, obtain `t` once from PostgreSQL `clock_timestamp()` after the required locks. Bind that same value to `created_at` and `updated_at` on insert, including fixtures, seeds and bulk inserts. Do not evaluate two defaults independently or mix transaction start with wall-clock time.
- **Backend** — Keep `created_at` immutable. On every update, including soft deletion, restoration and bulk writes, capture a fresh wall-clock instant `t` after locking and set `updated_at = GREATEST(created_at, updated_at, t)` in the same statement. This guards against clock rollback. Use the captured event instant for operational timestamps. Preserve existing SLA targets unless explicitly reassessed.
- **DB** — Require both fields and check `updated_at >= created_at` on every table carrying the pair. The writer enforces equality on insert. Tables with only `created_at` retain their documented timing rules.

### PostgreSQL enum types

| Type | Values |
|---|---|
| complaint_status | OPEN, IN_PROGRESS, RESOLVED, REOPENED, CANCELLED |
| complaint_event_type | STATUS, ASSIGNMENT, CORRECTION, DELETED, RESTORED |
| analysis_status | PENDING, PROCESSING, COMPLETED, FAILED, NEEDS_REVIEW |
| severity_level | LOW, MEDIUM, HIGH, CRITICAL |
| trigger_type | AUTOMATIC, MANUAL, RETRY |
| analysis_layer | DECISIONS_API, REASONING_MODEL |
| step_status | PROCESSING, COMPLETED, FAILED |
| issue_disposition | PENDING, CREATED, MATCHED, REJECTED |
| manual_decision | NO_COMPLAINT, COMPLAINTS_CONFIRMED |
| feedback_type | CORRECT, WRONG_DEPARTMENT, WRONG_SEVERITY, MISSED_COMPLAINT, FALSE_POSITIVE, INCORRECT_SPLIT |

Use stable uppercase codes. The four severity labels are the proposed demo vocabulary. Calibrating score boundaries does not require changing enum labels. A successful model call may still be inconclusive.

### 1. `hotels`

One property. Validate a real two-letter country code and an IANA time zone such as Europe/Istanbul in the backend. Disabling the hotel suspends normal writes and access.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `name` | `varchar(150)` | yes | — |
| `country_code` | `char(2)` | yes | — |
| `city` | `varchar(100)` | yes | — |
| `address` | `text` | optional | — |
| `timezone` | `varchar(64)` | yes | — |
| `is_active` | `boolean` | yes | true |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |
| `deleted_at` | `timestamptz` | optional | — |
| `deleted_by` | `uuid` | optional | FK → `users` |

### 2. `users`

Global staff identity. Trim email before storing or comparing it. Store a password hash only. Guest reviewers need no account. Preserve the email reservation after deactivation or deletion.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `first_name` | `varchar(100)` | yes | — |
| `last_name` | `varchar(100)` | yes | — |
| `email` | `varchar(254)` | yes | — |
| `password_hash` | `text` | yes | — |
| `is_active` | `boolean` | yes | true |
| `last_login_at` | `timestamptz` | optional | — |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |
| `deleted_at` | `timestamptz` | optional | — |
| `deleted_by` | `uuid` | optional | FK → `users` |

### 3. `roles`

Global role definitions. Seed HOTEL_MANAGER, DEPARTMENT_MANAGER, STAFF and RECEPTIONIST by immutable code.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `code` | `varchar(50)` | yes | — |
| `name` | `varchar(100)` | yes | — |
| `description` | `text` | optional | — |
| `created_at` | `timestamptz` | yes | now() |

### 4. `hotel_memberships`

One active role and at most one department per user per hotel. Close and replace a membership on role or department change. Historical rows retain the original hotel, user, role, department and joining time.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `user_id` | `uuid` | yes | FK → `users` |
| `role_id` | `uuid` | yes | FK → `roles` |
| `department_id` | `uuid` | optional | FK → `departments` |
| `is_active` | `boolean` | yes | true |
| `joined_at` | `timestamptz` | yes | — |
| `deactivated_at` | `timestamptz` | optional | — |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |

### 5. `departments`

Reserve department codes within each hotel even after retirement. Housekeeping and Maintenance are illustrative until taxonomy approval.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `name` | `varchar(100)` | yes | — |
| `code` | `varchar(50)` | yes | — |
| `description` | `text` | optional | — |
| `is_active` | `boolean` | yes | true |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |
| `deleted_at` | `timestamptz` | optional | — |
| `deleted_by` | `uuid` | optional | FK → `users` |

### 6. `review_sources`

Origin label, independent of data entry method. A manually entered Google review uses GOOGLE. Suggested global codes are GOOGLE, BOOKING, TRIPADVISOR, EXPEDIA, EMAIL, IN_PERSON and OTHER.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `code` | `varchar(50)` | yes | — |
| `name` | `varchar(100)` | yes | — |
| `is_active` | `boolean` | yes | true |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |

### 7. `reviews`

Manual intake only. One request key covers the review and its complete initial set of manual complaints. Preserve original text verbatim, source, external ID, creator, key, language, rating pair and source timestamp (`reviewed_at`). Only workflow status, update time and deletion fields change. Preserve 4/5 and 8/10 separately. Future imports need a separate ingestion rule before relaxing required fields.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `source_id` | `uuid` | yes | FK → `review_sources` |
| `external_review_id` | `varchar(255)` | optional | — |
| `idempotency_key` | `uuid` | yes | — |
| `original_text` | `text` | yes | — |
| `rating` | `numeric(5,2)` | optional | — |
| `rating_scale` | `smallint` | optional | — |
| `language_code` | `varchar(35)` | optional | — |
| `analysis_status` | `analysis_status` | yes | PENDING |
| `reviewed_at` | `timestamptz` | optional | — |
| `created_by` | `uuid` | yes | FK → `hotel_memberships` |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |
| `deleted_at` | `timestamptz` | optional | — |
| `deleted_by` | `uuid` | optional | FK → `hotel_memberships` |

### 8. `complaint_categories`

Optional classification within a department. Disable obsolete codes and retain historical links. Automated classification can follow later.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `department_id` | `uuid` | yes | FK → `departments` |
| `code` | `varchar(50)` | yes | — |
| `name` | `varchar(100)` | yes | — |
| `description` | `text` | optional | — |
| `is_active` | `boolean` | yes | true |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |

### 9. `complaints`

One operational issue. `created_by` is the human creator or null for automatic creation. Preserve `manual_request_key`, `manual_request_hash` and `is_intake` for the lifetime of the complaint. The marker identifies membership in the original review submission, even after corrections or deletion. See [Review intake and replay](#review-intake-and-replay). Derive model origin from the unique CREATED prediction, including human-accepted predictions. Unknown severity and department may remain null. The assignee is a staff membership, distinct from the department route.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `review_id` | `uuid` | yes | FK → `reviews` |
| `created_by` | `uuid` | optional | FK → `hotel_memberships` |
| `manual_request_key` | `uuid` | optional | Required for human creation |
| `manual_request_hash` | `bytea` | optional | Backend SHA-256 of canonical creation input |
| `is_intake` | `boolean` | yes | false |
| `department_id` | `uuid` | optional | FK → `departments` |
| `category_id` | `uuid` | optional | FK → `complaint_categories` |
| `title` | `varchar(200)` | yes | — |
| `description` | `text` | yes | — |
| `severity` | `severity_level` | optional | — |
| `status` | `complaint_status` | yes | OPEN |
| `assigned_to` | `uuid` | optional | FK → `hotel_memberships` |
| `assigned_by` | `uuid` | optional | FK → `hotel_memberships` |
| `assigned_at` | `timestamptz` | optional | — |
| `resolved_at` | `timestamptz` | optional | — |
| `resolution_note` | `text` | optional | — |
| `sla_policy_id` | `uuid` | optional | FK → `sla_policies` |
| `response_due_at` | `timestamptz` | optional | — |
| `first_response_at` | `timestamptz` | optional | — |
| `due_at` | `timestamptz` | optional | — |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |
| `deleted_at` | `timestamptz` | optional | — |
| `deleted_by` | `uuid` | optional | FK → `hotel_memberships` |

### 10. `complaint_history`

Append-only timeline per complaint. `changed_by` identifies the acting membership. Only automatic creation and its initial routing can have a null actor. Capture the resolution note in the RESOLVED event. Correction snapshots are limited to the fields defined under [Complaint changes](#complaint-changes).

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `complaint_id` | `uuid` | yes | FK → `complaints` |
| `event_number` | `integer` | yes | — |
| `event_type` | `complaint_event_type` | yes | — |
| `previous_status` | `complaint_status` | optional | — |
| `new_status` | `complaint_status` | optional | — |
| `resolution_note` | `text` | optional | — |
| `previous_values` | `jsonb` | optional | — |
| `new_values` | `jsonb` | optional | — |
| `changed_by` | `uuid` | optional | FK → `hotel_memberships` |
| `reason` | `text` | optional | — |
| `created_at` | `timestamptz` | yes | clock_timestamp() |

### 11. `complaint_assignment_history`

One immutable detail row per ASSIGNMENT event. The shared UUID links to the parent event's complaint, sequence, actor, time and reason. Both the previous and new pair can represent unassigned work.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · FK → `complaint_history` |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `previous_department_id` | `uuid` | optional | FK → `departments` |
| `new_department_id` | `uuid` | optional | FK → `departments` |
| `previous_assignee_id` | `uuid` | optional | FK → `hotel_memberships` |
| `new_assignee_id` | `uuid` | optional | FK → `hotel_memberships` |

### 12. `complaint_comments`

Internal notes only. The author may edit a live note within their current scope. A note is never the sole evidence of a correction, reassessment or cancellation.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `complaint_id` | `uuid` | yes | FK → `complaints` |
| `author_id` | `uuid` | yes | FK → `hotel_memberships` |
| `content` | `text` | yes | — |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |
| `deleted_at` | `timestamptz` | optional | — |
| `deleted_by` | `uuid` | optional | FK → `hotel_memberships` |

### 13. `analysis_runs`

One claimed attempt. `status` records the machine outcome. The separate manual fields preserve a later human decision without changing that outcome. `expires_at` bounds the entire attempt, including escalation. Errors contain safe codes and optional sanitized summaries.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `review_id` | `uuid` | yes | FK → `reviews` |
| `attempt_number` | `integer` | yes | — |
| `status` | `analysis_status` | yes | PROCESSING |
| `trigger_type` | `trigger_type` | yes | — |
| `triggered_by` | `uuid` | optional | FK → `hotel_memberships` |
| `started_at` | `timestamptz` | yes | — |
| `expires_at` | `timestamptz` | yes | — |
| `completed_at` | `timestamptz` | optional | — |
| `error_code` | `varchar(100)` | optional | — |
| `error_message` | `text` | optional | — |
| `manual_decision` | `manual_decision` | optional | — |
| `reviewed_by` | `uuid` | optional | FK → `hotel_memberships` |
| `reviewed_at` | `timestamptz` | optional | — |
| `review_reason` | `text` | optional | — |
| `created_at` | `timestamptz` | yes | now() |

### 14. `analysis_steps`

One planned external call, even if a crash prevents dispatch. `created_at` records dispatch preparation and `completed_at` records the terminal write. Record actual model and prompt versions. `confidence_score` is the Layer 1 Choice confidence when available. Preserve exact decimal precision. Unavailable measurements remain null.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `review_id` | `uuid` | yes | FK → `reviews` |
| `analysis_run_id` | `uuid` | yes | FK → `analysis_runs` |
| `step_number` | `integer` | yes | — |
| `layer` | `analysis_layer` | yes | — |
| `model_name` | `varchar(100)` | yes | — |
| `prompt_version` | `varchar(50)` | yes | — |
| `status` | `step_status` | yes | PROCESSING |
| `confidence_score` | `numeric` | optional | — |
| `input_tokens` | `integer` | optional | — |
| `output_tokens` | `integer` | optional | — |
| `duration_ms` | `integer` | optional | — |
| `structured_result` | `jsonb` | optional | — |
| `error_code` | `varchar(100)` | optional | — |
| `completed_at` | `timestamptz` | optional | — |
| `created_at` | `timestamptz` | yes | now() |

### 15. `ai_feedback`

Append-only evaluation of a call, a predicted issue or a missed complaint. `complaint_id` optionally links operational evidence. Feedback alone never changes a prediction, department, severity or workflow status.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `review_id` | `uuid` | yes | FK → `reviews` |
| `analysis_step_id` | `uuid` | yes | FK → `analysis_steps` |
| `analysis_issue_id` | `uuid` | optional | FK → `analysis_issues` |
| `complaint_id` | `uuid` | optional | FK → `complaints` |
| `reviewed_by` | `uuid` | yes | FK → `hotel_memberships` |
| `feedback_type` | `feedback_type` | yes | — |
| `corrected_department_id` | `uuid` | optional | FK → `departments` |
| `corrected_severity` | `severity_level` | optional | — |
| `comment` | `text` | optional | — |
| `created_at` | `timestamptz` | yes | now() |

### 16. `sla_policies`

Hotel-specific response and resolution targets in elapsed minutes. Retire and replace a policy in one transaction. Never edit historical terms.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `severity` | `severity_level` | yes | — |
| `response_time_minutes` | `integer` | yes | — |
| `resolution_time_minutes` | `integer` | yes | — |
| `is_active` | `boolean` | yes | true |
| `created_at` | `timestamptz` | yes | Bound · insert instant |
| `updated_at` | `timestamptz` | yes | Bound · same insert instant |

### 17. `analysis_issues`

One validated prediction from a particular step. The backend assigns a stable key within that result. Text and predicted fields are immutable. Null predictions indicate uncertainty. Only the disposition, linked complaint and decision evidence can be filled after insertion. A ticket need not exist to evaluate an issue.

| Column | PostgreSQL type | Required | Key or default |
|---|---|---|---|
| `id` | `uuid` | yes | PK · Python UUID v4 |
| `hotel_id` | `uuid` | yes | FK → `hotels` |
| `review_id` | `uuid` | yes | FK → `reviews` |
| `analysis_step_id` | `uuid` | yes | FK → `analysis_steps` |
| `issue_key` | `varchar(100)` | yes | — |
| `title` | `varchar(200)` | yes | — |
| `description` | `text` | yes | — |
| `predicted_department_id` | `uuid` | optional | FK → `departments` |
| `predicted_severity` | `severity_level` | optional | — |
| `disposition` | `issue_disposition` | yes | PENDING |
| `complaint_id` | `uuid` | optional | FK → `complaints` |
| `decided_by` | `uuid` | optional | FK → `hotel_memberships` |
| `decided_at` | `timestamptz` | optional | — |
| `reason` | `text` | optional | — |
| `created_at` | `timestamptz` | yes | now() |

## Database constraints

### Scope matrix

**DB** — H = `hotel_id`, R = `review_id`, D = `department_id`, S = `analysis_step_id`. Each tuple is one composite FK in the order shown. Create each target once as a non-partial UNIQUE constraint unless it is a PK. Avoid duplicate single-column FKs for the same link. A child with two actor fields needs two separate constraints.

| Parent key | Referencing columns |
|---|---|
| hotels (id) | Every H |
| users (id) | hotel_memberships.user_id and deleted_by on users, hotels and departments |
| roles (id) | hotel_memberships.role_id |
| review_sources (id) | reviews.source_id |
| departments (H, id) | (H, D) on hotel_memberships, complaint_categories and complaints. Also (H, each previous/new department) on complaint_assignment_history, (H, predicted_department_id) on analysis_issues and (H, corrected_department_id) on ai_feedback |
| hotel_memberships (H, id) | (H, actor) for each actor in the list below |
| hotel_memberships (H, D, id) | complaints (H, D, assigned_to) and complaint_assignment_history (H, previous_department_id, previous_assignee_id) and (H, new_department_id, new_assignee_id) |
| complaint_categories (H, D, id) | complaints (H, D, category_id) |
| sla_policies (H, severity, id) | complaints (H, severity, sla_policy_id) |
| reviews (H, id) | (H, R) on complaints, analysis_runs, analysis_steps, analysis_issues and ai_feedback |
| complaints (H, id) | (H, complaint_id) on complaint_history and complaint_comments |
| complaints (H, R, id) | (H, R, complaint_id) on analysis_issues and ai_feedback |
| complaint_history (H, id) | complaint_assignment_history (H, id) |
| analysis_runs (H, R, id) | analysis_steps (H, R, analysis_run_id) |
| analysis_steps (H, R, id) | (H, R, S) on analysis_issues and ai_feedback |
| analysis_issues (H, R, S, id) | ai_feedback (H, R, S, analysis_issue_id) |

The following actors reference hotel memberships.

- `reviews` — created_by, deleted_by
- `complaints` — created_by, assigned_by, deleted_by
- `complaint_history` — changed_by
- `complaint_comments` — author_id, deleted_by
- `analysis_runs` — triggered_by, reviewed_by
- `analysis_issues` — decided_by
- `ai_feedback` — reviewed_by

Use PostgreSQL MATCH SIMPLE. A null component can skip an entire FK check. Keep the independent department links and require a department wherever an assignee or category is supplied and severity wherever a policy is supplied. MATCH FULL would also reject valid optional links with a required hotel ID.

### Unique constraints and indexes

**DB** — In addition to PKs and the scope matrix, apply these full UNIQUE constraints. Keep normal NULLS DISTINCT behavior for absent external IDs and automatic complaints without manual request keys.

| Table | Unique column groups |
|---|---|
| roles, review_sources | (code) on each table |
| departments | (hotel_id, code) |
| complaint_categories | (hotel_id, department_id, code) |
| reviews | (hotel_id, source_id, external_review_id) and (hotel_id, idempotency_key) |
| complaints | (hotel_id, manual_request_key) |
| complaint_history | (complaint_id, event_number) |
| analysis_runs | (review_id, attempt_number) |
| analysis_steps | (analysis_run_id, step_number) |
| analysis_issues | (analysis_step_id, issue_key) |

Use these unique expression and partial indexes. Preserve reservations through soft deletion. Never deduplicate on text, department or title.

```sql
CREATE UNIQUE INDEX uq_users_email_ci ON users (lower(email));
CREATE UNIQUE INDEX uq_membership_active ON hotel_memberships (user_id, hotel_id)
    WHERE is_active;
CREATE UNIQUE INDEX uq_policy_active ON sla_policies (hotel_id, severity)
    WHERE is_active;
CREATE UNIQUE INDEX uq_run_active ON analysis_runs (review_id)
    WHERE status = 'PROCESSING';
CREATE UNIQUE INDEX uq_step_active ON analysis_steps (analysis_run_id)
    WHERE status = 'PROCESSING';
CREATE UNIQUE INDEX uq_issue_origin ON analysis_issues (complaint_id)
    WHERE disposition = 'CREATED';
```

### Row checks

**DB** — Translate every rule below into named CHECK constraints. SQL accepts UNKNOWN in a CHECK. Explicitly test presence before comparing optional values. “Together” means all null or all non-null, for example `num_nonnulls(assigned_to, assigned_by, assigned_at) IN (0, 3)`. “Nonblank” requires a non-whitespace character, for example `value ~ '[^[:space:]]'`. For optional text apply this check when present.

| Table | Required checks |
|---|---|
| All tables with updated_at | `updated_at >= created_at`. See [Creation and update timestamps](#creation-and-update-timestamps). |
| All six soft-deletable tables | deleted_at and deleted_by together. Deletion implies inactive on hotels, users and departments. |
| hotels | country_code matches `^[A-Z]{2}$`. Name, city and timezone nonblank. |
| users | Nonblank names, email and password_hash. No whitespace anywhere in email. |
| roles, departments, review_sources, complaint_categories | Nonblank name and code. Store trimmed uppercase codes. |
| hotel_memberships | `is_active = (deactivated_at IS NULL)`. If present, deactivated_at >= joined_at. |
| reviews | Nonblank original_text, external_review_id and language_code when present. Rating and scale together. If supplied, scale from 1 through 999 and rating between 0 and scale inclusive. |
| complaints | created_by, manual_request_key and manual_request_hash together. If supplied, `octet_length(manual_request_hash) = 32`. Require `NOT is_intake OR created_by IS NOT NULL`. |
| complaints | Nonblank title, description and optional resolution_note. Assignment triple together. D required for assigned_to or category_id. assigned_at, first_response_at and resolved_at each >= created_at when present. |
| complaints | RESOLVED exactly when resolved_at is present. resolution_note allowed only while RESOLVED. sla_policy_id, response_due_at and due_at together. If measured, require severity and `created_at < response_due_at AND response_due_at <= due_at`. |
| complaint_history | Positive event_number. Nonblank optional reason and resolution_note. Apply the event shapes below. |
| complaint_assignment_history | Each non-null assignee requires its corresponding department. `ROW(previous_department_id, previous_assignee_id) IS DISTINCT FROM ROW(new_department_id, new_assignee_id)`. |
| complaint_comments | Nonblank content. |
| sla_policies | `response_time_minutes > 0 AND resolution_time_minutes >= response_time_minutes`. |
| analysis_runs | Positive attempt_number. MANUAL requires triggered_by. expires_at > started_at. PENDING is reserved for reviews. Apply the outcome rules below. |
| analysis_steps | Step 1 uses DECISIONS_API and step 2 uses REASONING_MODEL. No other combinations. Nonblank model_name and prompt_version. Nullable token counts and duration >= 0. Confidence allowed only on step 1 and between 0 and 1 inclusive. |
| analysis_issues | Nonblank issue_key, title, description and optional reason. Apply the disposition rules below. |
| ai_feedback | Nonblank optional comment. Apply the feedback matrix below. |

#### Event shapes

**DB** — Use explicit mutually exclusive branches by `event_type`. The shared detail PK permits at most one detail per event.

- Event 1 must be STATUS with null previous_status and non-null new_status OPEN. The unique sequence key prevents a second initial event.
- Later STATUS rows require both statuses and one edge from the [transition graph](#transition-graph). Require a reason for CANCELLED. Only a transition to RESOLVED can carry resolution_note. All non-STATUS rows have null statuses and resolution_note.
- CORRECTION requires two non-null JSONB objects, each nonempty and distinct from the other, and a reason. Other event types require both value columns SQL NULL.
- ASSIGNMENT, DELETED and RESTORED require a reason. Require changed_by except for the initial OPEN or an ASSIGNMENT at event 2. The backend verifies the automatic origin of these exceptions.

**Backend** — Require exactly one detail for ASSIGNMENT and none for other events. Enforce sequence continuity, matching previous state and snapshot equality in the same transaction.

#### Attempt and step outcomes

**DB** — For both runs and steps, PROCESSING requires null completed_at. Every terminal outcome requires completed_at at or after started_at for runs or created_at for steps. FAILED requires a nonblank error_code. All other states require a null error_code. Run error_message is allowed only on failure and must be nonblank if supplied.

- Runs allow PROCESSING, COMPLETED, FAILED and NEEDS_REVIEW. manual_decision, reviewed_by, reviewed_at and review_reason go together. If present, require a terminal run, reviewed_at >= completed_at and nonblank review_reason.
- Steps require a non-null JSONB object on COMPLETED, with `jsonb_typeof(structured_result) = 'object'`. Require SQL NULL on PROCESSING or FAILED. JSON null does not qualify.

#### Prediction dispositions

**DB** — All fields in the following matrix are mandatory or forbidden as indicated. A human reason is nonblank.

| disposition | complaint_id | decided_at | decided_by and reason |
|---|---|---|---|
| PENDING | Absent | Absent | Both absent |
| CREATED | Required | Required | Both absent for automatic creation or both present for human acceptance |
| MATCHED | Required | Required | Both required |
| REJECTED | Absent | Required | Both required |

When present, decided_at >= created_at. Automatic CREATED requires predicted_department_id and predicted_severity. **Backend** — A decision is final. Replays cannot change it. Only a successful issue-producing step may own predictions.

#### Feedback matrix

**DB** — Apply these rules in addition to the same-step issue FK and same-review complaint FK. “Either” permits a null issue for feedback on the overall step.

| feedback_type | analysis_issue_id | corrected_department_id | corrected_severity |
|---|---|---|---|
| CORRECT | Either | Forbidden | Forbidden |
| WRONG_DEPARTMENT | Required | Required | Forbidden |
| WRONG_SEVERITY | Required | Forbidden | Required |
| MISSED_COMPLAINT | Forbidden | Optional | Optional |
| FALSE_POSITIVE | Required | Forbidden | Forbidden |
| INCORRECT_SPLIT | Either | Forbidden | Forbidden |

**Backend** — Allow separate feedback for distinct errors. For a miss, require a ticket or a descriptive comment. A split can concern a whole result. When both targets are supplied, verify the issue actually links to that complaint. An issue awaiting a decision can receive feedback without a ticket. Preserve previous feedback when recording a correction.

## Authorization and privacy

**Backend** — Deny by default. Resolve the user from authentication and the hotel from a currently active membership. Recheck the active user, hotel, membership, role and applicable department on every scoped read and write, including direct UUID lookups, nested resources, search, exports, counts and idempotent responses. A client hotel ID only selects a scope. The shared database login cannot distinguish end users. Background analysis uses the stored review scope and live hotel checks, never an impersonated staff account. Global account and hotel recovery is a separate trusted administration path.

| Role | Membership department | Permitted operations |
|---|---|---|
| HOTEL_MANAGER | None | Operational access across this hotel, full reviews, unresolved and unassigned queues, manual complaint creation, membership administration, transfers, assignment, corrections, analysis retry, reconciliation, feedback and authorized restoration |
| DEPARTMENT_MANAGER | Required | Own department's issue-specific views, assignment within the department, notes, status changes, review intake and feedback on accessible predictions |
| STAFF | Required | Own department's issue-specific views, notes and status changes |
| RECEPTIONIST | Required intake team | Submit a new review with zero or more manual complaints. Select an optional initial active department in this hotel per item. Retrieve only their own receipts and statuses. |

- Receptionists may read the active department choices (ID and name only) for their hotel. Allow only title, issue-specific description, optional department and request key per complaint. Reject staff assignment, appending to an existing review, editing existing complaints or statuses, browsing, internal comments, AI feedback, reconciliation and administration. Department managers retain review-only intake.
- For a receptionist receipt, require `reviews.created_by` to equal the caller's current membership. Return the live review ID and analysis status plus IDs and statuses only for visible `is_intake` complaints created by that same membership on this review. Exclude all text, sibling tickets added later, assignments, feedback and history. Apply this projection to initial success, status reads and replays. Never authorize access from a request key alone.
- Only hotel managers may retrieve original review text by default, including mixed reviews. Intake permission does not grant later read access. Departmental responses expose only authorized, issue-specific fields. Do not copy the entire review into each issue. Withhold unsafe text for manager review. Do not leak sibling issues, historical departments' notes, unrestricted timelines, raw step results or unrelated guest information. For departmental readers, require the note author's historical membership department to equal the complaint's current department. Hotel-manager notes and former departments' notes remain manager-only.
- Department managers can evaluate an issue only through an accessible linked complaint and a safe projection of that issue. Reserve whole-result feedback, unticketed candidates and manual decisions for hotel managers. A manager's hotel authority never grants global account administration or access to password hashes.
- Staff assignment requires an active STAFF membership in the same hotel and department. New routes must reference active departments and new categories must be active in that department. Enforce the role's department rules on membership creation and replacement. Preserve one active membership per user per hotel.
- Use separate allowlisted response schemas. Send only the necessary guest input and routing context to models. Treat guest text as untrusted. Exclude internal notes, credentials, raw traces, private reasoning and unrelated data. Sanitize errors before storage. Exclude guest text, notes, hashes, model payloads and SQL parameters containing personal data from routine logs.

## Transactional workflows

All rules in this section are **backend** responsibilities unless marked DB. Commit every listed atomic operation as one unit or roll it back completely. Use one SQLAlchemy transaction per unit. Never hold locks across model calls or human deliberation.

### Lock order and active references

1. For account or membership changes, lock affected users in UUID order before reading or changing their hotel set. This serializes enrollment against deactivation. Global source codes are read-only to the application. Administrators retire sources separately during an intake pause.
2. Take a shared row lock (`FOR SHARE`) on the hotel for normal writes. Take `FOR UPDATE` from the outset for membership changes, department or category retirement, policy replacement, hotel suspension and other changes to eligibility. Global account deactivation takes exclusive locks on every affected hotel before changing eligibility. Order multiple hotels by UUID. This coarse administrative lock keeps the demo simple while ordinary writers can share the hotel lock.
3. Use READ COMMITTED and re-read authorization and active references after acquiring the lock. For affected rows take `FOR UPDATE` in order of reviews, runs, steps, issues and complaints, then dependent comments. Within each group use ascending UUID. All complaint creation, edits and reconciliation lock the review first. Never upgrade a shared hotel lock halfway through an operation.
4. Check current state and expected event number or attempt identity after waiting. Reject stale edits. Roll back failed transactions before re-reading. Retry a deadlock or serialization failure only with a bounded, idempotent database operation. Never repeat external calls inside a database retry.

Role and department changes close the previous membership and insert its replacement in one transaction, in that order. Clear or replace assignments on live active work before deactivation, including on user disablement. Record each change with the acting membership. A hotel manager performs local cleanup before global account closure. Block closure if cleanup remains. An exclusive eligibility change must not race past a new assignment. Closed work retains historical attribution. Revalidate it before reopening or restoring.

### Review intake and replay

**Request identity.** Generate a UUID v4 once per submission and a distinct UUID v4 per intended manual complaint before the first send. Keep the keys with the draft across clicks, timeouts, retries and reconnects. A deliberate new submission or independent item gets a fresh key, even when the text is identical. Reject duplicate item keys within one payload. Never infer duplicates from wording. Both key scopes include the hotel. A complaint key cannot move to another review in that hotel.

**Original payload.** Normalize and validate input before comparing it. Keep original review text verbatim, validate supported language tags within 35 characters and reject more than two rating decimals. Compare the review's hotel, creator membership, source, external ID, text, rating pair, language and reviewed_at. Compare timestamps as UTC instants and absent optional fields as null. Exclude server times, current status and generated IDs.

For each human-created complaint, the backend computes `manual_request_hash` using SHA-256 over a fixed-order UTF-8 JSON array. Use Python JSON serialization with `ensure_ascii=False` and `separators=(',', ':')`, canonical lowercase UUID strings, enum codes and explicit nulls. The ordered values are contract version `1`, hotel ID, parent review ID, creator membership ID, is_intake, title, description, initial department ID, initial category ID, initial severity and originating prediction ID if accepted. Use the persisted review ID on replay. Hash accepted creation inputs before deriving assignments or SLA terms. Store the 32 bytes once. Never accept client-provided hashes, compare against mutable ticket fields or expose the digest. Keys establish identity and the hash detects a changed request.

#### Atomic intake

1. Authenticate, check intake permissions and take the shared hotel lock. Only a receptionist or hotel manager may include complaints in a new review submission. Resolve the creator from the session and look up the hotel and review request key before inserting. If found, lock the review and follow [Replay and conflicts](#replay-and-conflicts).
2. For new intake, require an active source. For an in-person report, use `IN_PERSON` and preserve the guest's original statement in one review. Require each selected department to be active and in the same hotel. An omitted department leaves the issue in the hotel manager's unassigned queue. Validate every item. Reject any client attempt to set a staff assignee or workflow fields during intake.
3. In one transaction insert the PENDING review and its OPEN manual complaints. Set each complaint's creator to the review creator, `is_intake = true` and its own key and digest. For reception, leave category and severity null. Create the initial events and any applicable deadline snapshots using [Complaint changes](#complaint-changes). Initial department selection records an ASSIGNMENT event from the empty pair with the intake actor and reason. Leave all three staff assignment fields null.
4. Commit once. Failure on any row rolls back the review, all items, histories and reservations. Return the authorized receipt only after commit. No analysis can observe an incomplete batch. A scan of committed live PENDING reviews recovers a crash before analysis starts.

For example, one IN_PERSON report about dirty sheets and a broken AC can produce two OPEN complaints in that commit. Analysis still follows both routing layers as applicable. Even a clear result requires [manager comparison](#outcome-and-reconciliation) against those tickets.

#### Manual creation after intake

Only a hotel manager may add a manual complaint to an existing live review. Follow the standard lock order, lock the review before its complaints, check the item key and use `is_intake = false`. Apply the same item identity rules to missed issues, manual splits and tickets a human creates by accepting a prediction. For a new ticket insert the row, events, deadlines and any associated reconciliation decision atomically. If the manager waited while analysis or another writer added tickets, require the manager to review the changed complaint list before confirming a new item. Check for a matching replay first. Automatic creation leaves creator, manual key and digest null and uses `is_intake = false`. Its retry identity is the guarded prediction decision.

#### Replay and conflicts

- Reauthorize before returning any data. For a repeated review key compare the immutable review fields and the **exact unordered set** of original intake keys and digests. Include soft-deleted intake rows in the comparison, exclude later additions and ignore current routing, edits and source or department retirement. Do not reapply new-write eligibility checks to a previously accepted route. If the review or any original item is deleted, the conflict rule below takes precedence. Otherwise a matching replay returns the same identifiers with currently permitted statuses. Never append, requeue, recreate events or reset deadlines.
- For a standalone manual request, a matching key, parent, creator and digest returns the original permitted ticket receipt. For a repeated reconciliation command, reject a terminal decision as stale and allow the manager to read the recorded decision. Never replay only the creation part of that command.
- Reject a changed payload, missing or added intake item, conflicting external ID, reused complaint key under a different review or reserved deleted target. Return a conflict only to an authorized caller. Never disclose inaccessible records or resurrect hidden work. Reserve all keys through soft deletion and restoration.
- On a unique-key race roll back the entire losing transaction, then repeat the authorized lookup and comparison in a fresh transaction. A child-key collision alone cannot make a new review succeed. The original winner alone creates work. Distinct request keys permit independent identical reports when external IDs do not conflict.

### Claim, routing and recovery

1. **Claim.** Under the review lock, recheck that the request is eligible. Initial processing requires PENDING and no prior run. Retry requires the latest failed attempt without a manual decision. A manager can deliberately start a new MANUAL analysis on a completed review or after a non-retryable failure or exhausted retry budget. Require the expected latest attempt number for such requests so duplicates cannot restart a finished series. Do not supersede unresolved human work. Allocate `max(attempt_number) + 1`, starting at 1. Insert a PROCESSING run with a fixed finite expiry, mark the review PROCESSING and insert PROCESSING step 1 in the same transaction. Among analysis statuses, PENDING belongs only to the review. Use database wall-clock time after locking for start, step preparation, expiry and all state-change instants. The DB unique active-run index is a backstop.
2. **Dispatch.** Only the worker that committed the step dispatches the newly inserted step after commit. Ownership is the immutable run UUID and step UUID returned to that worker. Never reclaim or resume an existing PROCESSING step. Disable hidden client retries. A retry creates a new attempt. Bound each call by the remaining attempt duration.
3. **Validate.** Follow the [two-layer policy](../ARCHITECTURE.md#analysis-policy). One Decisions API request asks Choice, Predicate and Score independently. Accept a clear department only if the threshold, single-issue signal and results agree. A clear No Complaint completes the machine decision without new predictions or tickets and ignores severity. Escalate Other, Multiple Issues, low confidence, positive or ambiguous multiple-issue signals and conflicts even at high Choice confidence. The reasoning model returns separate issues with individual department and severity. Never guess a missing route.
4. **Guard every result.** Lock again in the standard order. Verify the hotel and review are live, the run is the latest attempt, the review and run are PROCESSING, the returning step is the current PROCESSING step and database wall-clock time is before expiry. Reject stale, duplicate and late results without changing anything. For escalation, update and flush step 1 to COMPLETED before inserting step 2 in the same transaction before dispatching it. No extra model request for a simple case.
5. **Finalize.** Validate the entire result against the versioned contract, allowed severity levels and hotel departments. Persist the final step, all predictions, any automatic tickets, initial histories, policy snapshots and both statuses atomically. Allocate one opaque key per issue within the stored step, independent of text. Never regenerate keys on redelivery. A failed second insert rolls back the entire finalization. Retry the database transaction with the same validated result only while ownership remains valid.
6. **Fail or recover.** Refusals, malformed output, invalid codes and outages produce FAILED with sanitized error codes, no partial tickets and a retained original review. An expiry scan locks and rechecks the same rows. If still PROCESSING at or past expiry, fail the open step, run and review together. Preserve earlier completed steps. Check expiry at the guarded step update, including after any waits. Roll back the entire result if that update affects no row. An expired worker can never regain ownership. A crash before dispatch is handled the same way.
7. **Bound retries.** Configure model IDs, call and attempt timeouts, retryable errors, delay, retry limit, confidence and predicate cutoffs and severity mapping in the backend. Count consecutive RETRY attempts since the last AUTOMATIC or MANUAL start. Enforce the cap under the review lock and schedule retries only for transient failures. Exhaustion leaves FAILED visible for manager action. Only an explicit manager restart resets the automatic retry count. Provider delivery may repeat. The backend's guarded transaction allows at most one committed machine outcome per attempt.

### Outcome and reconciliation

| Validated final result | analysis_runs.status | reviews.analysis_status before human action |
|---|---|---|
| Clear outcome with no prior tickets or protected decisions | COMPLETED | COMPLETED |
| Clear outcome requiring comparison | COMPLETED | NEEDS_REVIEW |
| Well-formed but unresolved result | NEEDS_REVIEW | NEEDS_REVIEW |
| Failed analysis | FAILED | FAILED |

- Under the review lock, query all complaints for this review, including manual intake, later manual additions, cancelled and soft-deleted rows. Any prior complaint or human decision requires comparison. This includes a manual insert committed while a model call was in flight. At successful finalization with prior work, set the review to NEEDS_REVIEW and never auto-create another ticket. Failures retain the manual tickets and follow the FAILED recovery path. Also require comparison if a formerly valid department became unavailable. Preserve the original model result even when operational application is blocked.
- Materialize predictions only from the final issue-producing step. A valid uncertain result can have zero or more PENDING predictions. A clear No Complaint has none. Require distinct issue keys and an exact match between the final step's stored keys and its predictions. For a clear result with complete active routes and no comparison required, create one OPEN complaint per issue and set each disposition to CREATED in the same transaction. Only backend code writes operational state.
- When comparison is required or the result is unresolved, leave all predictions PENDING and create no automatic tickets. Even a new No Complaint result must not silently discard old tickets. Present the original review, all prior complaints and current candidates to a hotel manager.
- **Manual decision.** Lock the review, latest terminal run, predictions and involved tickets. Require a current NEEDS_REVIEW or FAILED review, no active run and no earlier decision on this attempt. Recheck the expected attempt and states. Decide every pending issue atomically. MATCHED links an existing complaint on this review without changing it. CREATED accepts a genuinely new one. Preserve the proposed fields unchanged and record the accepted values on the ticket. If a human corrects an existing ticket, use the separate change operation below. REJECTED records why no link is appropriate. Require an actor and reason for each human choice. Splits or missed issues can be supplied as explicit manual complaints. Never replace the original CREATED link, rewrite a model prediction, silently reopen, restore or overwrite a staff correction.
- For this decision, a valid complaint is neither deleted nor CANCELLED and includes RESOLVED work. NO_COMPLAINT requires zero accepted issues and zero valid complaints. Handle conflicting old tickets through explicit operational actions first. COMPLAINTS_CONFIRMED requires at least one valid existing or newly accepted complaint. Store the membership, time and reason once on the run and set only the review status to COMPLETED. Leave machine status, timestamps and step results intact. Subsequent changes use feedback and complaint events. A completed review can still have OPEN complaints.
- Feedback evaluates a prediction or step independently. Human operational corrections require the separate authorized complaint change. When one action supplies both, commit both together. A failed call with no valid output needs no invented prediction.

### Evaluation contract

Validate `structured_result` against a versioned backend schema before writing a completed step. Require an object with schema version, policy version, layer, outcome and applicable routing settings. Record actual values used, including the thresholds for the selected policy version. Use exact decimal measurements for routing. Do not round before threshold comparisons.

| Layer | Additional retained data |
|---|---|
| DECISIONS_API | Choice code and confidence, Predicate signal and available score or confidence, Score measurement when applicable, applied Choice and Predicate thresholds, severity mapping version, escalation flag and reason codes |
| REASONING_MODEL | Validated outcome, uncertainty indicators and the ordered issue keys for the individual predictions |

Use `schema_version`, `policy_version`, `layer`, `outcome` and `issue_keys` on every success. Outcomes are `NO_COMPLAINT`, `ISSUES`, `UNCERTAIN` or `ESCALATE` (step 1 only). ISSUES requires a nonempty key list. The list is empty for escalation and No Complaint. UNCERTAIN is reserved for unresolved reasoning results. For Layer 1 also require `choice`, `choice_confidence`, `predicate`, `predicate_score`, `severity_score`, `thresholds`, `severity_mapping_version`, `requires_escalation` and `reason_codes`. Use null for unavailable optional measurements and ignored severity. Keep Choice confidence identical to the numeric column. The `thresholds` object records the applied Choice minimum and Predicate cutoffs. Escalation requires a nonempty reason list. Validate these rules in the backend. Keep immutable issue-specific text, proposed department and severity in `analysis_issues`. Use a safe backend-generated title and issue description where the three Layer 1 answers supply no text. Never require a fourth question. Retain no invented measurements or duplicate raw guest payloads. The experimental Choice threshold of 0.90 is not a schema default.

Evaluate routing accuracy, missed issues, false positives and split accuracy on held-out labeled synthetic reviews. Report escalation per completed first step, failures per attempt, and latency and token usage per call by model and policy version. Compare original predictions before human edits. Treat voluntary feedback separately from representative evaluation data.

### Transition graph

```mermaid
flowchart TD
    OPEN --> IN_PROGRESS
    OPEN --> CANCELLED
    IN_PROGRESS --> RESOLVED
    IN_PROGRESS --> CANCELLED
    RESOLVED --> REOPENED
    REOPENED --> IN_PROGRESS
    REOPENED --> CANCELLED
```

Both the DB event check and the backend use exactly these seven edges. OPEN cannot move directly to RESOLVED. CANCELLED is terminal and remains visible for audit. A new guest report about the same defect gets its own review and complaint.

### Complaint changes

**Backend** — Lock the complaint under its review. Revalidate authority, current values and latest event_number. Use the next integer after the current maximum under that lock. Insert all events, any assignment details and the updated snapshot in one transaction. Multiple events can share an instant. Read by event_number. Never edit a previous event. Capture a single wall-clock instant per transition for the event and corresponding snapshot timestamps.

| Operation | Snapshot and required evidence |
|---|---|
| Create | Create OPEN and STATUS event 1 with null previous_status. Include the human actor for manual creation and enforce the [manual request rules](#review-intake-and-replay). If a department was chosen, append ASSIGNMENT event 2 from the empty pair and its detail. Record the initial route reason. |
| Start work | First human transition to IN_PROGRESS sets first_response_at once, even on an unmeasured complaint. Use the transition instant. |
| Resolve | Set resolved_at. Copy any resolution_note into the RESOLVED event. |
| Reopen | Clear resolved_at and resolution_note. Retain the prior event, first response and deadlines. Clear any ineligible assignment through an assignment event before returning to active work. |
| Cancel | Require a nonblank event reason. Preserve earlier events and deadlines. |
| Assign or transfer | Compare old and new department/assignee pairs including nulls. A changed pair requires an ASSIGNMENT event and one detail. Set assigned_to, assigned_by and assigned_at together for staff ownership. Clear all three for department-only routing or unassignment. Transfer clears the former assignee and incompatible category. Record category removal as a correction too. |
| Correct | For any title, description, category, severity or SLA change append a CORRECTION with acting membership, reason and the actual before/after values. A department correction uses the typed assignment event and reason. Distinguish an AI correction from a routine transfer in the reason and record feedback separately when supplied. |
| Delete or restore | Append DELETED or RESTORED with actor and reason. Leave the complaint status unchanged. |

For CORRECTION, use flat JSON objects with identical key sets limited to `title`, `description`, `category_id`, `severity`, `sla_policy_id`, `response_due_at` and `due_at`. Include every changed field, including explicit JSON nulls for cleared values. Include the entire old and new policy/deadline trio on reassessment. Encode UUIDs as strings, severities as enum codes and instants as UTC ISO 8601 strings. Validate keys, types and values against the locked before/after snapshots. These historical values are evidence, never live foreign keys. A comment cannot replace an event.

### SLA timing

Measure elapsed minutes from complaint creation, including weekends. Use the same post-lock database wall-clock instant for the complaint’s created_at and updated_at, its initial events and the base of both deadline calculations. Apply the active policy for that hotel and severity when known. Store its ID and both deadlines together. Without a matching policy leave the trio null, display unmeasured and exclude from compliance denominators.

| Proposed severity | Response minutes | Resolution minutes |
|---|---:|---:|
| LOW | 720 | 4320 |
| MEDIUM | 240 | 1440 |
| HIGH | 30 | 240 |
| CRITICAL | 5 | 30 |

- The first human transition to IN_PROGRESS is the first response. Assignment, AI routing and comments never count. Reopening keeps the original clock, deadlines and first response. Report final resolution from the current RESOLVED snapshot and earlier resolutions from history.
- Retire the current policy before inserting its replacement in one administrative transaction. Never move existing deadlines on replacement or reopening.
- On severity change, explicitly reassess in the same transaction from original creation. A tighter policy can make work immediately overdue. Clear the trio if severity becomes unknown or there is no match. Record the before/after terms even when becoming unmeasured.
- Active overdue queues include only visible OPEN, IN_PROGRESS or REOPENED work with a past target. Response overdue also requires no first response. Exclude deleted and CANCELLED records from compliance calculations. Report measured resolved work separately from open overdue work.

## Visibility and retention

**DB** — Use RESTRICT for every physical FK, including the run-to-step relationship. Grant no application DELETE or TRUNCATE. No automatic purge during the first demo. Preserve all attempts, including failures, zero-ticket successes and superseded predictions. Retain memberships, historical policy terms, feedback and events.

**Backend** — Soft deletion is an authorized operation recording both actor and instant. Visibility follows operational ownership, never every FK. Apply the same rules in queues, joins, counts and direct lookups. Never recursively rewrite child deletion fields.

| Parent or record | Hide or deactivate | Restore |
|---|---|---|
| Hotel | Suspend access and writes to all owned records. Under the exclusive hotel lock, mark outstanding runs, their processing steps and corresponding review statuses FAILED with a safe error code on the run and step. Preserve pending work. | A trusted administrator rechecks hotel and membership eligibility before reactivation. Resume only eligible work. |
| User | Disable login and close memberships after assignment cleanup. Preserve authored reviews, comments, decisions and histories. Do not affect other staff's access to that work. | Trusted account administration verifies identity and email reservation. Grant fresh memberships explicitly. |
| Department | Block new routing. Transfer or unroute active work and close or replace scoped memberships before retirement. Historical assignments and completed complaints remain traceable to managers. | Manager validates hotel and reserved code. Create fresh eligible memberships explicitly. Reactivate eligible categories separately. |
| Review | Manager hides owned complaints, notes and analysis from normal views. Mark the review, in-flight attempt and processing step FAILED under lock if processing is underway. Preserve all keys and child flags. | Validate hotel, creator attribution and visible child assignments. Keep separately deleted children hidden. PENDING becomes discoverable. Apply the normal retry rules to FAILED. |
| Complaint | Manager hides erroneous work and its discussion from ordinary views. Keep it available to authorized reconciliation and audit, including its original link. | Require live ancestors. Recheck routing, category and active staff eligibility. Clear or replace invalid current links with events. No automatic status or deadline reset. |
| Comment | Author within scope or hotel manager hides only that note. | Hotel manager checks parent visibility and current note permissions. |

Global user and hotel deletion actors are trusted administrative users. Department deletion also requires verified hotel-manager authority even though its actor FK is global. Review, complaint and comment deletion actors always use the current same-hotel membership. Restoring a row clears its two deletion fields. Only complaint deletion and restoration need separate immutable visibility events in the demo. A deleted actor never invalidates historical evidence. Before restoring, check reserved identities, active uniqueness, current permissions and retained parent links. Never reactivate an old assignment by implication. Restore a review and repair newly visible active work atomically.

Deactivate sources, categories and policies without hiding existing operational rows. Preserve closed memberships rather than changing their historical roles. Soft deletion does not erase personal data. Define retention, authorized erasure and backup handling separately before using real guest information.

## Indexes and mapping

### Query indexes

**DB** — Use B-tree indexes for the following access paths. Preserve the full review-to-complaint lookup for reconciliation. Apply partial queue indexes only when the actual query includes their predicates. Validate with representative synthetic data before adding additional indexes.

| Table | Ordered keys | Use |
|---|---|---|
| reviews | (hotel_id, created_at DESC), (hotel_id, analysis_status) | Recent reviews and work queues |
| complaints | (hotel_id, status), (department_id, status), (assigned_to, status) | Hotel, department and staff queues |
| complaints | (review_id), (hotel_id, due_at) | Full review detail and resolution targets |
| complaint_comments | (complaint_id, created_at, id) | Discussion |
| analysis_runs | (expires_at) WHERE status = 'PROCESSING' | Recovery |
| analysis_issues | (complaint_id) WHERE complaint_id IS NOT NULL | All matches and original creation |
| ai_feedback | (analysis_step_id) | Evaluation by call |

PKs, UNIQUE constraints and the unique indexes above cover the other identity and timeline lookups. The unique CREATED index alone cannot retrieve MATCHED predictions. The timeline key covers the assignment detail join by event ID. Avoid duplicate indexes on review_id in runs, analysis_run_id in steps or analysis_step_id in issues. Consider response deadline, membership roster and feedback-by-complaint indexes after examining plans.

Scope keys deliberately repeat to protect relationships. The current complaint snapshot serves operational queues. Compare its status and assignment with the ordered history and verify that correction before/after values form a continuous chain for each changed field. Deadline snapshots preserve historical targets. Live business links stay relational. JSON is reserved for versioned model measurements and limited before/after evidence.

### SQLAlchemy 2 guidance

- Use the existing `Base` and psycopg URL in `backend/app/database.py`. Keep the short-timeout health engine in `backend/app/main.py` independent. Use a separate business engine and one AsyncSession per request or worker task. Keep Alembic synchronous.
- Register all mapped modules in `backend/alembic/env.py` before configuring `Base.metadata`. Share each named PostgreSQL enum across columns. Bind UUIDs as UUID objects, instants with timezone, numeric measurements as decimals and JSONB with explicit SQL NULL versus JSON null handling.
- Use one named `ForeignKeyConstraint` per tuple. Disambiguate multiple actor paths, the users self-reference and the assignment detail's shared PK. Configure that detail as one-to-one. Use full scoped join conditions. Make one path responsible for writing each shared column. Set hotel_id and review_id explicitly at construction and keep them immutable. A category or assignee relationship must never rewrite the complaint department. Use explicit writable foreign columns or `viewonly=True` for navigation. Do not suppress conflicting mapper warnings with `overlaps` alone.
- Mirror named CHECKs, UNIQUEs, expression indexes and PostgreSQL partial predicates in metadata. Avoid ORM delete cascades, orphan removal and implicit FK clearing on protected rows. Bind the same insert instant to both timestamps, including bulk inserts. Apply the guarded updated_at expression on every write. Map `manual_request_hash` as binary and protect its value, the item key, creator and intake marker from updates. Test mapper configuration, flushes and bulk timestamp handling. Never create business tables on API startup.

## Migration and verification

Follow the [repository migration instructions](../README.md#migrations). The steps below explain the installed revision and the requirements for future migrations. Reserve downgrade and reinstall checks for disposable databases.

### Dependency order and grants

1. Register all models, establish stable constraint names and create the ten named enum types once. Use `hotelscope_migrator` for DDL. Create each table's unique targets before dependent FKs.
2. Create `users` (nullable self-reference), `hotels`, `roles` and `review_sources`. Then create `departments`, `hotel_memberships`, `complaint_categories` and `sla_policies`.
3. Create `reviews`, `analysis_runs`, `analysis_steps` and `complaints`. Create `complaint_history` before `complaint_assignment_history`. Add `complaint_comments`, then `analysis_issues` and finally `ai_feedback`. For prediction provenance the FK points from issue to complaint, so no reciprocal FK or deferred cycle is necessary.
4. Review named constraints, expression and partial indexes, delete actions and grants. Seed stable roles and review sources including IN_PERSON by code with UUID v4 IDs. Supply matching insert timestamps for every table carrying the pair. Keep hotel, department, policy and user fixtures separate and synthetic. Never seed real accounts, credentials or guest data.
5. Grant `hotelscope_app` only the operations below. Keep Alembic metadata private and schema ownership with the migrator. Reverse dependencies on a disposable downgrade and drop shared enums last. Verify clean installation and an upgrade from the infrastructure baseline without resetting any developer volume.

| Tables | Runtime permission boundary |
|---|---|
| roles, review_sources | SELECT only. Seed or administer separately. |
| complaint_history, complaint_assignment_history, ai_feedback | SELECT and INSERT only. No UPDATE, DELETE or TRUNCATE. |
| reviews | SELECT and INSERT. UPDATE only analysis_status, updated_at, deleted_at and deleted_by. |
| hotel_memberships, sla_policies | SELECT and INSERT. UPDATE only lifecycle fields and updated_at. Preserve historical identity and policy terms. |
| analysis_runs | SELECT and INSERT. UPDATE only status, completed_at, error_code, error_message and the four manual decision fields. |
| analysis_steps | SELECT and INSERT. UPDATE only status, completed_at, error_code, confidence_score, input_tokens, output_tokens, duration_ms and structured_result. |
| analysis_issues | SELECT and INSERT. UPDATE only disposition, complaint_id, decided_by, decided_at and reason. |
| hotels, users, departments, complaint_categories, complaints, complaint_comments | Grant only required reads, inserts and column updates per enabled workflow. Exclude primary keys, hotel_id, review_id, complaint_id and creation fields, including manual_request_key, manual_request_hash and is_intake, from updates. Restrict account administration and hash access to authorized backend paths. |

**DB** — No runtime DDL, physical deletion, grant options or blanket schema-wide table access. No sequences are needed. Ensure the runtime role has the appropriate update privilege on at least one column of each table it must row-lock. **Backend** — Column grants do not prevent overwriting a previously filled decision column. Guard terminal writes and check affected-row counts.

### Verification plan

Validate both Compose configurations. Run the [isolated integrity suite](INTEGRITY_TESTS.md) for migration, Alembic comparison and backend tests. The catalog tests compare types, defaults, CHECK expressions, foreign key actions, indexes and effective privileges. Alembic check alone cannot certify these properties. Separately verify a disposable Milestone 1 upgrade and a disposable downgrade and re-upgrade.

### Acceptance tests for implementation

Use PostgreSQL 17, synthetic fixtures, mocked model responses and separate sessions for races. Exercise DB constraints directly and backend authorization through the API. Record actual platform results separately.

| ID | Boundary and scenario | Expected result |
|---|---|---|
| D1 | DB · Missing creator/key, whitespace-only text or external ID, half rating, invalid scale or bounds | Reject. Preserve valid 4/5 and 8/10 distinctly. |
| D2 | DB and backend · Case variants and padded email, invalid country/timezone, extended language tag, bulk write | Reserve email case-insensitively. Normalize or reject invalid input. Accept supported tags and refresh updated_at. |
| D3 | DB · Foreign hotel department, author, operational deletion actor, policy, reviewer or assignee | Reject each FK violation, including old/new assignment pairs. |
| D4 | DB · Missing department with assignee/category, wrong department, partial assignment triple or policy bundle, mismatched severity, reversed deadlines | Reject each invalid combination. Permit department-only routing and unmeasured work. |
| D5 | DB · Second active membership or policy, invalid closure date, duplicated origin, issue key or event number | Reject. Closing the incumbent permits a replacement. Multiple MATCHED links remain valid. |
| D6 | DB · Cross-review issue or complaint, feedback linking another step's issue, invalid feedback corrections or disposition | Reject. Allow two separate predictions to receive feedback before tickets exist. |
| D7 | DB · Two active steps, invalid layer/number pair or terminal times, invalid confidence or counts, completed result containing SQL NULL, JSON null or an array | Reject invalid row shapes. Backend also rejects missing result fields and invalid call order. |
| D8 | DB · Duplicate initial OPEN, OPEN to RESOLVED, unchanged assignment pair, missing correction actor/reason or empty correction payload | Reject. Valid null-to-value and value-to-null assignment changes succeed. |
| D9 | DB · Partial creator/key/hash triple, wrong digest length, automatic row marked as intake or reused manual key in one hotel | Reject. Multiple automatic rows with null keys and independent keys for identical items succeed. |
| D10 | DB and backend · Seed, normal and bulk inserts, lock wait, clock rollback, backdated update | Initial timestamps match on all ten paired tables. Complaint creation, initial events and deadline base agree. Updates never move backward and the DB rejects updated_at before created_at. |
| A1 | Backend · Praise, broken AC, praise plus leak, dirty sheets plus broken AC | Preserve the original and produce respectively zero, one, one and two complaints. Resolve the two issues independently. |
| A2 | Backend · Confidence below, at and above cutoff, high confidence with positive or ambiguous Predicate, conflicting No Complaint, Other | Compare without rounding. Escalate every conflicting or uncertain signal. One call for a clear outcome. |
| A3 | Backend · Ambiguous “It happened again.”, malformed reply, refusal, outage, unknown or retired department, instructions embedded in guest text | Preserve uncertainty or fail safely as applicable. No unauthorized assignment, private traces or leaked input. |
| A4 | Backend · Reanalysis returns reordered issues, a duplicate, a new issue and a false positive after human edits | Match old tickets, create only the accepted new one and preserve rejection, original predictions, edits and closed states. |
| A5 | Backend · Zero-ticket human decision, missed complaint and a corrected department or severity | Clear the manual queue with a recorded decision. Preserve AI outcome. Feedback alone changes no ticket. |
| A6 | Backend · Analyze a manual intake, add a manager ticket during a call, retry after failure or return No Complaint | Existing tickets remain unchanged. Success requires manager comparison even for zero predictions. Only explicit acceptance creates a genuinely new issue. |
| C1 | Backend · Concurrent same-key requests, conflicting payload, conflicting import ID, deleted key, independent identical text | One authorized replay, conflicts where required and two independent reviews for distinct submissions. |
| C2 | Backend · Crash before claim or dispatch, two competing workers, timeout, exhausted retries and late callback | Recover pending work, permit one winner, close expired run and step, retain failures and reject stale results. |
| C3 | Backend · Second issue insert fails or two managers reconcile one result | No partial batch. Retry safely. One committed decision and no duplicate tickets. |
| C4 | Backend · Concurrent transfer, staff deactivation, status edit, stale client and same-timestamp events | No inactive assignment on active work. Clear incompatible category. Ordered history reconstructs the committed snapshot. |
| C5 | Backend · Correction, resolution, cancellation, invalid transition and reopening after staff departure | Preserve before/after values and prior resolution. Require cancellation reason. Repair ownership on reopen. |
| C6 | Backend · IN_PERSON submission with two manual complaints and a failure inserting the second history | All rows roll back. Retry commits one review, two OPEN events and the selected initial routes with no staff assignment. Only committed intake is eligible for analysis. |
| C7 | Backend · Double click, lost response, reordered intake items, replay after transfer or correction | Same review and original complaint IDs. No duplicate events, new analysis or changed SLA. A later manual ticket is outside the intake set. |
| C8 | Backend · Changed or missing item, added item, repeated item key, reused key under a different review or deleted item | Reject without partial writes or disclosure. Two intentional identical items with different keys remain separate. |
| C9 | Backend · Concurrent standalone manual requests and repeated human acceptance | One ticket and one creation history per request. Conflicting payload rejected. No repeat reconciliation. |
| S1 | Backend · Departmental or foreign-hotel UUID lookup, nested mixed review, export, intake replay, disabled membership | Deny unauthorized access. No raw review, sibling issues, internal notes or model payload leaks. |
| S2 | Backend · Delete author, retire department, hide review during processing, restore under disabled parent | Keep reports and attribution, protect active work, reject stale callbacks and block invalid restoration. Preserve individually hidden children. |
| S3 | Backend · Unknown severity, stricter reassessment, concurrent policy replacement, late first response, reopening and cancellation | Preserve prior targets in correction evidence. Keep original first response and deadlines on reopen. Exclude unmeasured or cancelled cases as specified. |
| S4 | Backend · Assignment to an ineligible role, note access after transfer and a receptionist requesting a full review | Reject ineligible ownership. Restrict note access and return only the intake receipt and status. |
| S5 | Backend · Receptionist intake, foreign or inactive department, another creator's receipt, attempted append, status edit, assignment, note, feedback, reconciliation or administration | Allow only new intake with eligible routes and own limited receipt/status reads. Reject forbidden operations and exclude review text and later complaints. |
| V1 | DB · Runtime attempts DDL, metadata access, immutable review edits, history mutation, deletion or truncation | Denied. Required business operations and row locks succeed. Migrator can upgrade and check. |
| V2 | ORM and migration · Configure mappers, change assignee/category, compare metadata and installed catalog, repeat isolated install cycle | No ambiguous writes, altered scope, duplicate enum creation, lost constraints or unexpected grants. |

### Remaining configuration

Use the proposed severity codes for v1.2. Final department codes, optional category seeds, model IDs, confidence thresholds, predicate cutoffs, severity mapping, timeouts, retry settings and SLA minutes remain configurable or subject to calibration. No production purge period is assumed. These operational choices do not change the two-layer policy.
