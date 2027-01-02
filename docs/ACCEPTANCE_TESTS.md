# Milestone 3.9D acceptance evidence

Milestones 4.2A and 4.2B add [separate v1.4 database and ORM checks](INTEGRITY_TESTS.md#authentication-migration-tests). The remaining [Milestone 4 acceptance plan](AUTHENTICATION.md#delivery-and-acceptance) is prospective. This historical evidence covers injected identities. It does not certify browser authentication, v1.4 or external business routes.

Milestone 4.2C.1 adds [recovery and credential regressions](INTEGRITY_TESTS.md#authentication-migration-tests). On Windows with Linux x86-64 PostgreSQL 17.12, separate custom dumps of a populated v1.3 database and a released v1.4 database passed restoration, guarded provisioning and head checks. The latter preserved terminal records and invalidated outstanding proofs. Four new test methods brought the 4.2C.1 inventory to 389 including frontend health checks. The historical 3.9D counts below remain unchanged. Native macOS and ARM64 execution remain unverified.

Milestone 4.3 added 21 [credential checks](INTEGRITY_TESTS.md#credential-checks) for 410 distinct tests including frontend health. Global proof confers no hotel access.

Milestone 4.4A adds 18 [session database checks](INTEGRITY_TESTS.md#session-checks), four migration checks and two additional archive cases. The 4.4A inventory totaled 434 distinct tests including frontend health.

Milestone 4.4B added 25 [session service checks](INTEGRITY_TESTS.md#session-checks), bringing the historical total to 459. These exercise the internal Python boundary on synthetic inputs.

Milestone 4.4C.1 adds HS44C-R01 through HS44C-R03 for credential error classification, inventory consistency and the installed PostgreSQL interface. See the [current inventory](INTEGRITY_TESTS.md#automated-inventory) and [regression backlog](INTEGRITY_TESTS.md#review-regression-backlog). Milestone 4.5A adds [HTTP and proxy checks](INTEGRITY_TESTS.md#http-checks) and opposite-switch and logout-all acknowledgement regressions. Protected business requests and React workflows remain planned.

Milestone 4.5A.1 adds eight distinct [regression tests](INTEGRITY_TESTS.md#http-checks) and extends existing browser, proxy and worker checks. The 4.5A.1 inventory was 460 discovery methods, 27 opt-in methods and six frontend health tests, totaling 493.

Milestone 4.5B adds 34 [authenticated business checks](INTEGRITY_TESTS.md#authenticated-business-checks), including HS44C-R09 and R10. The [current inventory](INTEGRITY_TESTS.md#automated-inventory) counts each method and frontend test once. The new cases exercise real session bindings against internal services on disposable PostgreSQL 17. Business HTTP routes remain planned.

Milestone 4.5C closes HS44C-R12 through [password-change checks](INTEGRITY_TESTS.md#password-change-checks) and extends [migration and recovery coverage](INTEGRITY_TESTS.md#authentication-migration-tests). The inventory grows from 536 to 556 distinct tests. React password management remains planned.

Milestone 4.6A adds [operator, browser and transaction tests](../backend/tests/test_account_codes.py) plus two [migration and recovery cases](INTEGRITY_TESTS.md#authentication-migration-tests). Milestone 4.6B adds [31 administration regressions](../backend/tests/test_administration.py) and two migration and recovery cases. Milestone 4.6C.1 adds [18 lifecycle regressions](INTEGRITY_TESTS.md#administration-checks) and two migration and recovery cases. The [inventory](INTEGRITY_TESTS.md#automated-inventory) includes 632 Python and six frontend health tests. The full frontend suite has 22 tests including those six.

Scope is the internal backend on disposable PostgreSQL 17 at v1.3
(`b83c29e41f06`). The 3.9D journeys started from `baaea0e`. Final pre-merge regressions extend `76f8e44`. See the [demo](DEMO.md) for the
timeline and [isolated run instructions](INTEGRITY_TESTS.md) for reproduction.
Use the [v1.3 contract](DATABASE.md#v13-contract) and [approved outcomes](../PROJECT.md#milestone-31-approved-outcomes)
where they supersede older requirements.

**Verified** means implemented and exercised at the stated boundary. Database rows
below refer to executed SQL or migration checks. Business rows require service or
rule tests. **Partial** identifies a remaining part of a wider requirement.
**Deferred** identifies deliberately later functionality. **Blocked** would mean
an unresolved defect prevents verification. No blocked case was identified in these runs.
The primary test passed on two separate fresh installations.

Test names below omit the `test_` prefix on both module and method. For example,
`intake.visit_atomic_evidence_receipt_and_no_analysis` is in
[backend/tests/test_intake.py](../backend/tests/test_intake.py). An entire module
denotes coverage distributed across its cases. Migration modules use their literal names.

## Integrated business journeys

All methods in this table belong to [Acceptance](../backend/tests/test_acceptance.py).
The shared fixture starts with empty hotels and supplies memberships. Business writes
use service transactions. A separate connection reads committed data, refreshing
existing identities. Expected values use independent event times and counts.

| ID | Verified behavior | Implementing services | Method | Status |
| --- | --- | --- | --- | --- |
| Primary | IN_PERSON replay, two routes, two human comparisons, linked corrections, claims, direct resolution, rejection and revised approval, scoped notes, 11 deliveries, read time, 2/2 response and staff compliance | Intake, Access, Analysis, Reconciliation, Work, Lifecycle, Queue, Discussion, Inbox, Report | `dirty_sheets_and_broken_ac` | Verified |
| A | One completed review, zero complaints, undefined staff rate | Intake, Analysis, Report | `praise` | Verified |
| B | One automatic HIGH AC ticket per review. Layer 1 supplies no optional suggestions. A separate Layer 2 fixture retains category and type through operational correction and approval | Analysis, Queue, Work, Lifecycle, Report | `automatic_ac` | Verified |
| C | Uncertain translation, restricted reconciliation, rejection, corrected manual creation and 1/2 severity correction | Analysis, Reconciliation, Feedback, Report | `uncertain_translation` | Verified |
| D | Failed attempt retained, one successful retry, one ticket and one route notice | Analysis, Report | `outage_and_retry` | Verified |
| E | Start at 5 minutes, missed action at 1,441, late plan, breached target at 1,500, revision and on-time approval at 1,600. All three escalation kinds persist | Lifecycle, SLA evaluator, Queue, Report | `critical_improvement` | Verified |
| F | Transfer removes ownership and previous team access. First response stays with Maintenance and closure with Housekeeping | Work, Discussion, Inbox, Lifecycle, Report | `transfer_during_work` | Verified |
| G | Cancel, reactivate, resolve twice with one reopening. 75 elapsed minutes include 30 cancelled, 20 closed and 25 working | Lifecycle, Queue, Report | `cancel_reactivate_and_reopen` | Verified |
| H | Emergency disablement clears running work, freezes a proposal and isolates replacement membership. Rejection repairs the disabled assignment | Deactivation, Lifecycle, Work, Queue, Inbox, Report | `emergency_replacement` | Verified |
| I | Shared user supervises one hotel and works as staff at another. Separate counts, notes, inboxes, access and command scope | Access, Analysis, Reconciliation, Queue, Work, Lifecycle, Discussion, Inbox, Report | `two_hotels` | Verified |
| Race | PostgreSQL confirms a blocked comparison. A concurrent manual insert invalidates it. Refresh matches one ticket with no partial decision | Intake, Reconciliation | `manual_creation_blocks_stale_reconciliation` | Verified |

## Database baseline

These IDs follow the [original acceptance list](DATABASE.md#acceptance-tests-for-implementation).
For D1 through D10 and V1, unqualified method names refer to
[database_integrity](../backend/tests/test_database_integrity.py).
Service authorization is assessed separately below.

| ID | Behavior and implementation boundary | Automated evidence | Status and limits |
| --- | --- | --- | --- |
| D1 | Review input, text and paired rating bounds in PostgreSQL and IntakeService | `review_required_fields_ratings_and_text`, `intake_requests` | Verified |
| D2 | Global identity reservation, country format and bulk timestamps | `global_identity_and_country`, `timestamp_pairs_bulk_and_guarded_updates` | Partial. Future identity and hotel administration own real country, timezone and language validation and normalization |
| D3 | Scoped organization, operational actors, policy and assignment FKs | `review_and_operational_actor_scope`, `assignment_history_shared_key_and_both_scopes`, `manual_decision_timing_and_analysis_actor_scope` | Verified at persistence boundary |
| D4 | Complaint assignment bundle, category and policy scope, deadlines | `assignment_and_category_scope`, `sla_policy_scope_deadlines_and_retirement` | Verified |
| D5 | Active uniqueness, closure, issue origins, matches and sequence | `membership_scope_and_replacement`, `issue_dispositions_origins_and_matches`, `independent_complaint_lifecycles_and_ordered_history` | Verified |
| D6 | Prediction and feedback links, dispositions and correction shape | `same_review_and_step_links`, `feedback_matrix_and_pending_predictions`, `analysis_recovery.authorization_and_evidence_relationships` | Verified |
| D7 | Run and step state, order, confidence, JSON and measurements | `run_outcomes_and_active_attempt`, `step_shapes_measurements_and_escalation`, `analysis_contracts`, `analysis_races` | Verified |
| D8 | Event shapes, correction evidence and assignment pairs | `event_shapes_and_corrections`, `assignment_history_shared_key_and_both_scopes` | Verified |
| D9 | Manual key, creator, version and digest reservation | `manual_identity_and_hotel_scoped_reservations`, `intake_requests.versioned_fingerprints` | Verified |
| D10 | Timestamp pairs, monotonic updates and event bases | `timestamp_pairs_bulk_and_guarded_updates`, `intake.visit_atomic_evidence_receipt_and_no_analysis`, `work.waiting_claim_loses_visibility_after_transfer` | Verified for DB timestamps and service lock rechecks. No physical host clock manipulation |
| V1 | Restricted application role, row locks, immutable evidence and DDL denial | `effective_runtime_privileges`, `runtime_role_denies_immutable_updates_and_physical_deletion`, `runtime_row_locks_and_lookup_access`, `health` | Verified |
| V2 | ORM mapping, shared enums, installed catalog and reinstall | `models`, `models_v13`, `installed_schema_definitions`, `migration_safeguards.test_valid_round_trip` | Verified |

## Baseline service behavior and failure paths

| ID | Behavior and service | Automated evidence | Status and limits |
| --- | --- | --- | --- |
| A1 | AnalysisService routes praise, AC, praise with leak and two issues | Primary, A, B, `analysis.fixture_matrix` | Verified with scripted results |
| A2 | Exact routing thresholds, conflicting predicate or choice and escalation | `analysis_contracts`, `analysis.fixture_matrix` | Verified for mock policy |
| A3 | Uncertain, refused, malformed, retired or unknown routes and untrusted text | C, D, `analysis.retired_route_and_invalid_category`, `analysis_contracts.guest_instructions_cannot_select_fixtures_or_faults` | Verified with fixtures |
| A4 | Reconciliation preserves corrected or closed work through reordered, duplicate, new and rejected predictions | Primary, C, `analysis_recovery.reordered_and_duplicate_matches_preserve_correction_and_sla` | Verified across cases |
| A5 | Zero-ticket decision, miss and feedback independent of operational corrections | `analysis_recovery.previously_rejected_and_unticketed_feedback`, `analysis_recovery.unsupported_language_and_prior_step_feedback_require_comparison`, `analysis.team_feedback_and_hotel_corrections` | Verified |
| A6 | Existing manual work forces comparison even after failure or no complaint | Primary, `analysis_races.provider_wait_allows_manual_writer_and_replay`, `analysis_recovery.no_complaint_and_failed_analysis_with_existing_intake` | Verified |
| C1 | IntakeService replay, conflicting keys, hidden reservations and distinct equal submissions | `intake.concurrent_conflicting_payload`, `intake.concurrent_external_reservation_and_child_collision`, `intake.hidden_targets_reserved_and_filtered`, `intake.distinct_keys_identical_reports_and_hotel_scoped_identity` | Verified |
| C2 | AnalysisService competing workers, interrupted dispatch, timeout, retry budget, expiry and stale delivery | `analysis_races.concurrent_claim_and_delivery`, `analysis_races.expiry_while_waiting_for_review_lock_and_recovery`, `analysis_recovery.interruption_before_dispatch_and_retry_budget` | Verified |
| C3 | Analysis and reconciliation rollback and one winning decision | Race, `analysis_races.failure_after_writes_and_at_commit`, `analysis_races.competing_managers_cannot_both_split` | Verified |
| C4 | Work, Lifecycle and Deactivation serialize transfer, assignment, deactivation and start | F, H, `work.race_assignment_against_transfer`, `lifecycle.transfer_wins_before_start` | Verified |
| C5 | Lifecycle transition guard, cancellation, reopening and repair | G, `lifecycle.all_prohibited_commands_leave_snapshot_and_history_intact`, `lifecycle.deactivation_clears_live_owner_but_preserves_closed_attribution` | Verified |
| C6 | Intake history, required notification and commit failures roll back before visibility or retry | Primary, `intake.second_history_or_notice_failure_rolls_back_and_is_invisible`, `intake.commit_failure_cannot_release_receipt` | Verified |
| C7 | Replay after reorder, edits, transfer or later additions | `intake.concurrent_duplicate_order_and_one_set_of_evidence`, `intake.matching_replay_after_edits_retirement_and_later_ticket`, `work.manual_confirmation_and_replay_after_real_transfer` | Verified |
| C8 | Exact intake set, distinct item keys, conflicts and deleted targets | `intake_requests`, `intake.hidden_targets_reserved_and_filtered`, `intake.matching_replay_after_edits_retirement_and_later_ticket` | Verified |
| C9 | Standalone creation and repeated acceptance | Race, `intake.concurrent_standalone_and_stale_list`, `analysis.new_issue_acceptance_and_repeated_decision` | Verified |
| S1 | AccessService, projections and report isolation | Primary, I, `business_access`, `reporting.access_replacement_and_ancestor_visibility` | Partial. Export and external authorization belong to future API work |
| S2 | Retirement, hidden ancestors, historical authors and stale callbacks | `discussion.hidden_note_restore_after_transfers_and_membership_replacements`, `analysis_races.nonlive_review_rejects_callback`, `lifecycle.department_retirement_requires_settled_work_and_no_members` | Partial. Future administration owns global account deletion and review or complaint hide and restore commands |
| S3 | SLA reassessment, late response, missing terms and closed gaps | G, `work.reassessment_waits_for_concurrent_policy_replacement`, `reporting.reassessment_preserves_breach_and_overdue_is_separate`, `sla` | Verified |
| S4 | Ownership eligibility, note scope and receipt fields | Primary, F, `work.invalid_targets_and_permission_matrix` | Verified |
| S5 | Reception intake and denials across implemented services | Primary, `intake.permissions_and_replacement_membership`, `analysis_recovery.authorization_and_evidence_relationships`, `business_access` | Partial for future administration and external routes |

## Milestone 3 contract

The [v1.3 scenarios](BUSINESS_LOGIC.md#acceptance-scenarios) also cover the
[permission matrix](PERMISSIONS.md), [catalog](CATEGORIES.md), [clock examples](SLA.md#worked-examples),
[alerts](NOTIFICATIONS.md), [analysis contract](ANALYSIS.md) and [reporting](REPORTING.md).

| ID | Behavior and owner | Automated evidence | Status and limits |
| --- | --- | --- | --- |
| V13-01 | Alembic fresh install and populated upgrade, historical data and backfills | `migration_history`, `migration_safeguards`, `database_integrity.installed_schema_definitions` | Verified |
| V13-02 | Atomic failure, retry and downgrade safeguards | `migration_history`, `migration_safeguards.test_valid_round_trip` | Verified |
| V13-03 | Scoped mentions, deliveries, policies, classification, submission identity and runtime privileges | `database_integrity.mention_scope_retirement_and_recipient`, `database_integrity.notification_sources_thresholds_and_read_time`, `database_integrity.submission_decisions_and_history_insert_privileges`, `database_integrity.policy_scope_generated_for_legacy_and_typed_terms`, `models_v13` | Verified at persistence boundary |
| V13-04 | Synthetic setup repeatability, legacy and retired terms | `analysis.v13_04_two_hotels_and_retired_configuration`, I | Verified |
| V13-05 | Atomic reception batch, replay and visibility | Primary, C1, C6–C8, `intake.review_only_metadata_and_exact_immutable_inputs` | Verified |
| V13-06 | Versioned replay and accepted prediction provenance | `intake.v1_after_edits_and_no_version_fallback`, `intake.standalone_v1_replay_after_transfer_and_reclassification`, C9 | Verified |
| V13-07 | Current authority, note visibility, limited receipts, historical attribution and report scope | Primary, F–I, `business_access`, `discussion`, `inbox`, `reporting` | Partial. No exhaustive permission cross-product for unimplemented administration, issue text editing, review restoration or UI choices |
| V13-08 | WorkService competing manager and staff claims, stale edits, deactivation and ownership | `work.concurrent_employee_manager_claim`, `work.waiting_assignment_rechecks_recipient_deactivation`, `reporting.v13_17_one_review_two_owners`, C4 | Verified |
| V13-09 | Start before classification, manual and linked confirmation, optional category and correction history | Primary, B, `lifecycle.unclassified_start_staff_ownership_confirmation_and_direct_cycles`, `work.decided_suggestion_is_scoped_and_preserved_on_human_correction` | Verified |
| V13-10 | Lifecycle graph and independent review, stale or competing decisions | Primary, `lifecycle_rules.all_command_and_state_pairs`, `lifecycle.pending_freeze_scope_and_immutable_decisions`, `lifecycle.r13_three_way_decision`, `lifecycle.r14_replaced_manager_cannot_review_or_inherit_proposal` | Verified |
| V13-11 | Approval freeze, allowed notes, withdrawal, deadlines, emergency and planned disablement | H, `lifecycle.planned_and_emergency_disable_then_repair`, `discussion.pending_freeze_resolution_and_reopening`, `lifecycle.r12_approval_races_deadline_revision`, `work.frozen_and_inactive_work_rejects_all_changes` | Verified |
| V13-12 | Cancellation codes, duplicate safeguards, return ownership and retired route repair | G, `lifecycle.cancel_codes_pre_response_cancellation_and_retired_route_repair`, `lifecycle.duplicate_targets_history_scope_and_chains`, `lifecycle.reciprocal_duplicates_across_reviews` | Verified |
| V13-13 | SLA replay, boundaries, conservation and historical authority for cancellation, reopening and reactivation | Primary, G, S3, `sla`, `sla_services`, `evidence`, `reporting.m01_staff_cancellation_cannot_shorten_response` | Verified across service and clock tests |
| V13-14 | Critical response, provisional and alternate action credit, deadline guards and preserved breaches | E, `sla.provisional_credit_loss_and_alternate_mitigation`, `sla_services.critical_pending_loss_of_credit_and_deadline_revision`, `reporting.critical_provisional_missing_late_and_revised`, `reporting.m02_retained_response_overdue_then_breached`, `reporting.m02_retained_action_before_and_after_late_mitigation`, `reporting.m02_retained_final_after_revision_and_cancellation`, `reporting.m02_missing_then_late_deadline` | Verified |
| V13-15 | Bounded evaluator, recipient uniqueness, reassessment, read state, mention retirement and rollback | Primary, H, `sla_services.concurrent_evaluators_skip_held_lock`, `sla_services.threshold_failure_rolls_back_assignment_and_earlier_notification`, `discussion_races`, `inbox` | Verified |
| V13-16 | Mock dispatch, masking, failure recovery, protected corrections and reconciliation | Primary, A–D, Race, `analysis.v13_16_multilingual_masking_and_versions`, `analysis_contracts`, `analysis_recovery`, `analysis_races` | Verified within synthetic boundary |
| V13-17 | ReportService denominators, attribution, calendar, feedback and a read snapshot during concurrent assignment, classification and start | Primary, C, E–I, `reporting.concurrent_assignment_classification_and_start`, `reporting_calendar`, `reporting_analysis`, `reporting.m03_cet_daily_keys_in_both_periods`, `reporting.version_bounded_batches_and_no_delivery`, retained SLA cases in V13-14 | Verified |

## Inventory and future work

The [backend tests](../backend/tests) at the 3.9D milestone contained 355 discovery cases. Counts below are
distinct tests. Repeating a scenario on a fresh project adds no new case.

| Area | Modules and counts | Total |
| --- | --- | ---: |
| End to end | acceptance 11 | 11 |
| Analysis | analysis 7, analysis_contracts 6, analysis_races 8, analysis_recovery 10 | 31 |
| Access and policy | business_access 16, policies 8 | 24 |
| Persistence and health | database_integrity 31, health 5, migration_v13 6, models 8, models_v13 10 | 60 |
| Discussion and inbox | discussion 12, discussion_inputs 4, discussion_races 10, inbox 9 | 35 |
| Intake | intake 24, intake_requests 6 | 30 |
| Lifecycle | lifecycle 29, lifecycle_rules 6 | 35 |
| Reporting | reporting 23, reporting_analysis 3, reporting_calendar 4 | 30 |
| Timing and evidence | sla 15, sla_services 33, evidence 21 | 69 |
| Complaint work | work 25, work_rules 5 | 30 |
| Separate migration projects | migration_safeguards 7, migration_history 1 | 8 |

The 3.9D backend and migration inventory totaled 363. The six existing
[frontend health checks](../frontend/tests/health.test.mjs) exercise connection
status only. They are separate from the PostgreSQL test projects.

| ID | Status | Remaining owner and limit |
| --- | --- | --- |
| Transport | Deferred | Future business HTTP routes must pass restored session identities and exercise external authorization and error handling. Frontend integration owns business screens and dashboard navigation. |
| L-01 | Deferred to Milestone 6 | Concurrent dispatch with the same ownership handle can call a provider twice. Database finalization guards prevent duplicate committed outcomes. Require single dispatch per handle and a concurrency test before enabling live providers. |
| Live analysis | Deferred | Future provider integration and governance own D-66, D-67 and D-69, production masking, calibration, retention and real provider validation. No model quality claim follows from scripted responses. |
| Operations | Deferred | Future operations work owns deployment scheduling, delivery beyond the inbox and production load validation. Synthetic clocks and query counts establish no throughput guarantee. |
| Later product scope | Deferred | Product and engineering retain attachments, shifts, automatic allocation, formal transfer queues and materialized analytics per the [delivery plan](BUSINESS_LOGIC.md#incremental-delivery). |

The final independent review gave a conditional go. [Focused regressions](INTEGRITY_TESTS.md#final-pre-merge-regressions) cover M-01 through M-03.
