# HotelScope authentication and identity

**Milestone 4.1 decisions · Milestone 4.2A database implementation · Milestone 4.2B ORM parity · Milestone 4.3 credentials · Milestone 4.4A session functions · Milestone 4.4B session services · Milestone 4.5A HTTP authentication · Milestone 4.5B business authorization · Milestone 4.5C password change · Milestone 4.6A account codes · Milestone 4.6B administration · Milestone 4.6C.1 lifecycle**

This is the authoritative record for authentication. The [project scope](../PROJECT.md#milestone-41-approved-scope) and [architecture](../ARCHITECTURE.md#milestone-41-authentication-design) link here. AUTH-D01–16 are approved. The migrations, restricted database primitives, ORM mappings, internal password and session services and their regression tests are implemented. Seven browser authentication endpoints are implemented. Internal business services validate authenticated sessions. Internal hotel administration and trusted suspension tooling are implemented. React supports login, session restoration, eligible hotel display and current-device logout. Examples of tuning values and operational procedures remain subject to verification.

| Boundary | Status |
| --- | --- |
| Milestone 3 | [v1.3](DATABASE.md#v13-contract) at `b83c29e41f06`, restricted SQLAlchemy services, trusted synthetic principals, [internal acceptance evidence](ACCEPTANCE_TESTS.md), FastAPI health probe and React connection status |
| Milestone 4.2A | [Database v1.4](DATABASE.md#v14-database-infrastructure) and [staged provisioning](../README.md#upgrade-to-v14). |
| Milestone 4.2B | [SQLAlchemy mappings](../backend/app/models/authentication.py) and [isolated persistence checks](INTEGRITY_TESTS.md#authentication-migration-tests). |
| Milestone 4.3 | [Internal credential service](#internal-credential-service) and [regression tests](INTEGRITY_TESTS.md#credential-checks). |
| Milestone 4.4A | [Session database interface](#session-database-interface) and [PG17 regressions](INTEGRITY_TESTS.md#session-checks). |
| Milestone 4.4B | [Internal session service](#internal-session-service) and [offline and isolated regressions](INTEGRITY_TESTS.md#session-checks). |
| Milestone 4.5A | [Browser authentication](#http-contract) and [HTTP tests](INTEGRITY_TESTS.md#http-checks). |
| Milestone 4.5A.1 | [Logout availability, peer admission and strict browser requests](#http-contract) with [permanent regressions](INTEGRITY_TESTS.md#http-checks). |
| Milestone 4.5B | [Transactional authorization](#business-transaction-authorization) and [isolated business checks](INTEGRITY_TESTS.md#authenticated-business-checks). |
| Milestone 4.5C | [Authenticated password change](#authenticated-password-change) and [HS44C-R12](INTEGRITY_TESTS.md#password-change-checks). |
| Milestone 4.6A | [Trusted provisioning and redemption](#trusted-account-operations) and [regressions](../backend/tests/test_account_codes.py). |
| Milestone 4.6B | [Hotel and global administration](#hotel-and-account-administration) and [regressions](../backend/tests/test_administration.py). |
| Milestone 4.6C.1 | [Suspended credential replacement](#suspended-credential-replacement), [administrative ordering](#administrative-ordering) and [regressions](INTEGRITY_TESTS.md#administration-checks). |
| Milestone 5 | General business REST APIs, including hotel membership administration and external enforcement of the [permission matrix](PERMISSIONS.md) |

**Reading guide**

- [Decisions](#decision-register) · [Accounts and memberships](#identity-and-membership-lifecycle) · [Legacy users](#legacy-users)
- [Authentication flow](#authentication-and-authorization-flow) · [Sessions](#sessions-and-concurrency) · [HTTP contract](#http-contract)
- [Database](#v14-database) · [Privileges](#ownership-and-privileges) · [Migration and recovery](#migration-and-recovery)
- [Delivery gates](#delivery-and-acceptance) · [Permanent regressions](#permanent-regressions) · [Remaining risks](#remaining-checks-after-44b)

## High-level design

React submits credentials to FastAPI through the same-origin proxy. The backend throttles attempts, verifies Argon2id credentials through a restricted database path and commits a PostgreSQL session and security evidence before setting an HttpOnly cookie. The browser holds a random secret. PostgreSQL stores its digest and enforces a persistent, revocable lifetime through the application’s session checks.

FastAPI restores a global identity with a private session binding. Each human business operation resolves that user's current authority for the requested hotel inside its own transaction. A suspended user, expired session or unavailable authentication store cannot authorize a request. Recovery requires a trusted operator and single-use evidence. This fits the current React, FastAPI and PostgreSQL Compose deployment without another server. The health probe cannot establish authentication readiness.

## Decision register

The letters retain the alternatives from the 4.1 review. Each row gives the selected behavior, its rationale, the security tradeoff and the delivery boundary.

### Architecture and persistence

| ID | Approved choice and rationale | Alternatives and security implications | Boundary |
| --- | --- | --- | --- |
| AUTH-D01 | **A** PostgreSQL opaque sessions in HttpOnly cookies support immediate server revocation and independent devices. | JWT access and refresh pairs help distributed clients but require rotation and revocation state. Signed client sessions simplify storage but complicate logout. Accept a database lookup and protect against CSRF. | 4.2–4.5, no JWT or refresh endpoint |
| AUTH-D02 | **C** Dedicated restricted login with narrow credential functions limits verifier exposure. | Expanded business grants break isolation. Direct credential column grants to an auth login are simpler but allow bulk reads. Privileged functions require explicit ownership, safe name resolution and execute tests. | 4.2–4.3, no business credential grants |
| AUTH-D03 | **C** Persist sessions, single-use tokens and append-only security events together for revocation, recovery and accountability. | Sessions alone lose auditability. Sessions plus events lack atomic redemption evidence. Three tables increase privacy and retention obligations. | 4.2, synthetic data only |
| AUTH-D04 | **B** Add nullable `users.activated_at` alongside `is_active`. Record first activation separately from current eligibility. | A flag alone conflates pending and suspended users. A full status enum duplicates existing lifecycle fields. A null timestamp fails closed even for an active legacy row. | 4.2 and 4.6, no inferred activation |
| AUTH-D05 | **A** Trusted operator tooling separates global authority from hotel roles. | A web administrator expands the privileged surface. Giving managers global control risks cross-hotel takeover. Offline operations require verified operator access and attribution. | 4.6, no fifth business role or public bootstrap |

### People and access

| ID | Approved choice and rationale | Alternatives and security implications | Boundary |
| --- | --- | --- | --- |
| AUTH-D06 | **B** Employees activate with single-use codes and choose their passwords. **C** Direct provisioning makes synthetic demos repeatable. | Temporary passwords expose usable credentials to administrators. Direct provisioning bypasses employee activation and must be restricted to verified synthetic environments. | 4.6 and 4.9 |
| AUTH-D07 | **A** Operator-assisted single-use recovery works without email. | Automated email needs verified delivery. Omitting recovery strands users. Operator identity checks must prevent social engineering. | 4.6, no public recovery request |
| AUTH-D08 | **B** Prevent planned loss of the final eligible manager. Allow emergency revocation even for that manager. | Always blocking removal retains compromised access. Unrestricted removal risks accidental lockout. Only trusted recovery can restore missing authority. | 4.6, retain emergency regressions |
| AUTH-D09 | **A** A valid user with zero eligible memberships can manage their own account with an empty hotel list. | Rejecting login or automatically disabling the account confuses employment with identity. No hotel data or operations are available without live authority. | 4.5–4.7 |

### Sessions, credentials and deployment

| ID | Approved choice and rationale | Alternatives and security implications | Boundary |
| --- | --- | --- | --- |
| AUTH-D10 | **B** Expire after 30 idle minutes or 8 hours total, whichever comes first. | A shorter idle limit reduces unattended exposure but interrupts work. Longer sessions increase exposure on shared devices. | 4.4, server time |
| AUTH-D11 | **B** Limit each user to five concurrent sessions. Atomically revoke the oldest active session on overflow. | One device disrupts legitimate work. Unlimited devices accumulate forgotten credentials. Concurrent logins must serialize. | 4.4, across all hotels |
| AUTH-D12 | **A** Revoke every session on password change or recovery, including the requesting device. | Rotating only the current session adds complexity. Retaining old sessions preserves stolen access. Require fresh login. | 4.4–4.6 |
| AUTH-D13 | **A** No remember-me persistence on shared workstations. | Optional long-lived cookies increase exposure. Trusted-device registration needs additional controls. Browser closure is unreliable. | Entire Milestone 4 |
| AUTH-D14 | **A** Accept 15–128 characters and reject blocklisted passwords. Argon2id protects stored verifiers. | Shorter composition-based rules encourage predictable choices. Shorter passwords with MFA require another factor. Bound hashing resources and allow password managers. | 4.3, all password-setting paths |
| AUTH-D15 | **A** Defer MFA for the synthetic academic demonstration. | Manager-only or universal MFA reduces password compromise risk but adds enrollment and recovery work. Require a production readiness review before real deployment. | Demo only, no production clearance |
| AUTH-D16 | **A** Retain synthetic security evidence for the disposable demo environment lifetime. | Indefinite production storage increases privacy exposure. A fixed real retention period needs governance. Expiry still applies to every credential. | Separate approved production policy required |

## Identity and membership lifecycle

A `users.id` UUID identifies one person across hotels. Email is a reserved login identifier. A `hotel_memberships.id` identifies one employment context. Preserve one active membership per user and hotel. Preserve closed memberships, historical actor IDs and original role and department attribution. Never repurpose an identity or transfer its history.

| Operation | Authority and conditions | Result |
| --- | --- | --- |
| Create identity | Trusted operator verifies the intended person and email. No public registration. | New user inactive, activation null, mandatory hash populated with an unusable verifier of a discarded random secret. Reserve email even after deletion. |
| Activate | Operator privately delivers a code to the verified employee. Require the pending state, current valid activation grant and new password. | Atomically consume the code, set the real password, first activation instant and active flag, and record evidence. Require login. |
| Bootstrap or recover hotel | Trusted operator verifies hotel and intended activated, eligible person. Check expected manager state under lock. | Create a fresh HOTEL_MANAGER membership without a department. Never replace an incumbent or reset an existing credential implicitly. |
| Enroll or change employee | Hotel manager acts only within their own hotel with a validated target, permitted role and eligible same-hotel department. | HOTEL_MANAGER has no department. DEPARTMENT_MANAGER, STAFF and RECEPTIONIST require one. Close and flush before replacement in one transaction. |
| Select hotel | Return only the caller's currently eligible hotel choices. | Zero means identity access only, one selects automatically, multiple display a chooser. Keep selection per tab. A hotel ID requests scope only. |
| Change password | Account owner presents a live session, valid CSRF proof, current password and policy-compliant new password. | Replace verifier and invalidate all sessions and outstanding codes atomically. |
| Replace a compromised password | A verified operator declares compromise and separately issues a private code for the current suspension. | The employee chooses a different password. The identity remains suspended pending independent review and explicit reinstatement. |
| Recover password | Trusted operator verifies identity independently and privately issues a reset code for an activated, eligible account. | Single successful redemption sets a new password and invalidates all sessions and other codes. No automatic login, activation or reinstatement. |

**Onboarding privacy.** A manager may authorize a local membership using a verified referral scoped to the intended hotel and person. Route unresolved enrollment privately to the operator. Never expose a global email lookup, arbitrary user-ID search, global existence flag or other hotel roster. Use the same external acknowledgement for unknown, pending, suspended and already registered addresses. Do not attach an account on email knowledge alone. Verify the intended person and recheck manager scope before committing. Existing users keep their credentials and unrelated memberships.

### Legacy users

Add `activated_at` with no default or backfill. Leave every existing hash, active flag, reservation, membership, timestamp and historical reference untouched. Neither a valid-looking hash, a fixture placeholder, `last_login_at` nor membership history proves activation, mailbox ownership or successful verification. Do not generate grants, synthetic events or credentials during migration.

Login and session validation require `activated_at IS NOT NULL`, `is_active` and no deletion. A legacy null is **not sufficient evidence of a pending invitation**. Deny automatic activation and password reset. Require operator review of identity, account restrictions and retained memberships before an explicit enrollment with fresh credentials. Record the actual activation time only on completion. Never repurpose a disabled or deleted row through activation. Resolve ambiguous restrictions manually. An activation timestamp is not email-verification evidence.

Only trusted tooling may issue or reissue an activation grant. Require recorded enrollment authorization for that user, with no subsequent suspension or deletion. Neither a pending account nor a suspended pending account has an activation timestamp. Use the operator's issuance and suspension events plus the outstanding grant to distinguish them. Ambiguous or missing evidence requires operator review. Record a new authorization only after that review, never by reconstructing history.

Before enabling access, inventory hotels whose managers cannot authenticate after upgrade. Arrange verified enrollment or trusted recovery. Do not count an unactivated, suspended or deleted account as a usable last manager. Preserve historical Milestone 3 fixtures as internal principals with no implicit browser login.

### Changes to access

- **Planned changes.** Apply the [administrative lock order](BUSINESS_LOGIC.md#transactions-and-races). Lock all affected users by UUID before discovering their hotel set, then affected hotels in UUID order FOR UPDATE from the outset. Re-read eligibility and count distinct eligible hotel managers in the resulting state. Reject planned closure, demotion, replacement or global disablement that removes the last one. Serialize competing changes. Follow existing frozen-work settlement, assignment repair, notification and evidence rules. Complete local cleanup before planned global closure.
- **Hotel emergency.** Preserve [DeactivationService](../backend/app/business/deactivation.py). Revoke local eligibility even for the last manager. Inconsistent evidence must not block revocation. Leave inconsistent work untouched, retain frozen assignments, clear eligible running assignments with evidence and expose manager cleanup. Required database writes still commit together or roll back. No automatic approval or promotion. Other hotels and the global password remain unaffected.
- **Global emergency.** Only a trusted operator can suspend the account. Under ordered user and affected hotel locks disable login, revoke every session and outstanding code and record the emergency in one short transaction. Do not condition this security action on reconstructing a complaint ledger. Preserve frozen and disputed evidence for separately authorized local remediation. A failed commit is not a successful revocation. Escalate immediately and contain access operationally if persistence is unavailable.
- **Restoration.** Suspension preserves first activation. Revoke pending codes even for an already inactive account. Reinstatement requires explicit operator review, reconciliation of retained memberships and fresh grants where closed. Prevent silent restoration of emergency-suspended access or assignments. No previous session or token becomes valid again. Preserve the [visibility and retention rules](DATABASE.md#visibility-and-retention).

## Authentication and authorization flow

1. Accept bounded JSON with unexpected fields forbidden. Trim email, reject remaining whitespace, validate syntax and the 254-character limit, and use the same case-insensitive comparison as `uq_users_email_ci`. Do not reinterpret dots or aliases. Never trim passwords.
2. Throttle before costly verification. Retrieve one credential through the auth-only function. Use equivalent dummy verification for unknown or unusable accounts. Return the same public failure for wrong, unknown, unactivated, suspended, deleted and malformed credentials. Avoid observable differences in response shape and throttling.
3. Verify outside long-held locks. In a short transaction lock the user and recheck eligibility, login identifier and unchanged verifier. Reject stale verification after a competing reset or suspension. Upgrade obsolete Argon2id parameters on success. Commit session creation, eviction, guarded `last_login_at` and `updated_at` changes and required evidence before releasing the cookie. Rollback returns no success.
4. On every protected request validate the cookie and account against PostgreSQL. Supply the request-local [IdentityProvider](../backend/app/business/actors.py) with its private server binding. The synchronous `current_user_id()` returns the already validated principal. Never accept test principals from HTTP.
5. Inside each [business transaction](../backend/app/business/sessions.py) keep `resolve_actor` and the [existing policies](../backend/app/business/policies.py). Check current user, live hotel, active membership, role shape, applicable live department, ownership and visible parents. Recheck after waits and on every retry. Keep [reports](../backend/app/business/reporting/__init__.py) in one read-only repeatable-read snapshot using `resolve_snapshot_actor`. Background evaluators and analysis retain their own authority.
6. Return only the operation's permitted projection after commit. Replacement memberships inherit no former receipt, authorship or inbox rights. For approval **and rejection**, compare the submitting and acting memberships' immutable user IDs, including after a role change. A new browser session cannot bypass [independent review](BUSINESS_LOGIC.md#complaint-lifecycle).

### Password and abuse controls

Count Unicode code points after consistent NFC normalization. Preserve spaces, permit paste and password managers, never truncate and reject common, compromised and context-specific choices against a local blocklist. No mandatory character mixtures or routine expiration. Require replacement on compromise. Follow [NIST password guidance](https://pages.nist.gov/800-63-4/sp800-63b.html).

Use a maintained Argon2id library with unique random salts, encoded parameters and bounded work off the async event loop. See the [measured configuration](#internal-credential-service). Cap concurrent hashes and bound input before hashing. See [OWASP password storage](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html).

Bound attempts by normalized identifier and trusted client address, including unknown accounts. Protect login, current-password checks, code issuance and redemption. The [demo defaults](#deployment-and-limits) are five failures per identifier in 15 minutes with progressive 30-second to 15-minute cooldowns and 30 login requests per minute per address. Bound key count, retention and concurrency. Avoid permanent attacker-triggered lockouts. Single-process memory limits reset on restart and cannot coordinate workers. Require shared enforcement before scaling. Never trust arbitrary forwarded client headers.

### Internal credential service

Milestone 4.3 implements [password operations](../backend/app/authentication/passwords.py) and [global credential checks](../backend/app/authentication/credentials.py). All sixteen decisions above still apply. This is a library boundary. FastAPI shares this service through the session adapter.

**Setting a password.** Use `await hash_password(password)` on every future setting path. The backend accepts strict Unicode strings up to 512 input code points before NFC processing, enough for canonical decompositions of 128 characters. Reject strings that cannot be encoded as strict UTF-8, including lone surrogates. Count 15–128 code points after NFC. Spaces, tabs, case, punctuation and non-Latin characters remain significant. Reject blank choices and compare the entire normalized password against the versioned local set using a stripped, case-folded copy only. Never alter the value hashed after NFC. A rejection raises `PasswordRejected` with no input details. There is no composition or periodic expiry rule.

The reproducible v1 demo blocklist lives in the password module. It combines curated common and exposed examples, repeated digits, keyboard and numeric sequences, familiar passphrases and HotelScope variants with predictable years and suffixes. It never contacts an external service. This small sample will miss many compromised passwords. Before real use, source and regularly refresh a vetted, locally indexed breach corpus with reviewed provenance, coverage and update integrity. Also review deployment-specific terms and compromise response. Verification uses the same NFC and length bounds without reapplying the setting blocklist during a cost upgrade.

**Argon2id.** The pinned [argon2-cffi API](https://argon2-cffi.readthedocs.io/en/stable/api.html) supplies independent random 16-byte salts and a 32-byte output. Write v19 with 65,536 KiB, three passes and one lane. This exceeds the [OWASP baseline](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html) of 19 MiB, two passes and one lane while limiting memory to 64 MiB per running hash. Before native verification accept only canonical v19 Argon2id encodings up to 128 bytes with those field lengths, 19,456–65,536 KiB, two or three passes and one lane. Other formats fail closed. Review the allowlist explicitly before future parameter changes.

A shared per-process executor runs at most two native jobs, including dummy checks and replacement hashing. Ten total admitted jobs bound queued work. Excess demand fails with `CredentialsUnavailable`. Cancelling an await does not free capacity until the underlying job finishes. Budget for 128 MiB of simultaneous Argon2 workspace plus Python, libraries and other application memory **per process**. This bound does not implement account or network throttling.

**Measurement.** In the [isolated runner](INTEGRITY_TESTS.md#credential-checks), Python 3.13.18 on Docker Desktop Linux with 28 logical CPUs and about 15.5 GiB available, warm up with dummy generation, a hash and a correct verification. Time ten batches at each width with a monotonic clock, including dispatch and NFC, excluding database access. Values below are median milliseconds for the whole batch. Peak RSS covers the whole benchmark process.

| Linux image | One hash | One verification | Two parallel hashes | Two parallel verifications | Peak RSS KiB |
| --- | ---: | ---: | ---: | ---: | ---: |
| x86-64 native | 90.1 | 91.2 | 99.6 | 99.7 | 163236 |
| ARM64 emulated on x86-64 | 414.7 | 405.2 | 407.5 | 413.5 | 204372 |

These measurements support the demo starting point on this host. Native Apple Silicon and deployment load still require measurement. No constant-time response or production capacity guarantee follows.

**Verification.** Open `credential_service()` once as an async context manager and share the service within that event loop. It disposes its own engine on exit. Use `await service.verify(email=..., password=...)`. No other caller fields are accepted.

1. Bound raw email input at 1,024 characters, trim outer whitespace and enforce 254 characters. Accept an unquoted dot-separated local part up to 64 characters and a dotted domain with 1–63 character alphanumeric or hyphen labels, without edge hyphens. Preserve spelling, dots and aliases. PostgreSQL compares both sides with `lower` under the unique index's semantics. This syntax subset performs no mailbox or DNS verification.
2. Use a separate SCRAM connection as `hotelscope_auth`, with two pooled connections, no overflow and finite checkout, connection, statement and lock timeouts. Close the first READ COMMITTED transaction after `auth_lookup_versioned` at the current head. Unknown, inactive, deleted, unactivated and unusable rows take a dummy verification for well-formed password inputs using a random discarded secret hashed once per service. Invalid inputs, bad proofs and stale state raise the same `InvalidCredentials`. Unsupported encodings never select native costs. Historical costs and input rejection can still produce timing differences.
3. Verify and prepare any same-password upgrade off the event loop with no connection held. A fresh transaction rechecks email, UUID, eligibility and verifier. For upgrades, `auth_rehash` first locks and compares the original value and writes REHASH evidence with a fresh request UUID. A subsequent lookup in that transaction must see the same account and replacement. A concurrent rename therefore rolls back both writes. Competing upgrades have one winner. No automatic replay after stale proof or uncertain commit.
4. Release only a frozen UUID result after commit. SQL parameters and debug rows are suppressed. Encodings use redacted secret wrappers internally. Database and worker failures surface as a sanitized availability error. Do not enable local-variable capture, SQL result tracing or credential payload logging. No per-account verifier cache, password in SQL, session issuance, login timestamp, business principal or hotel access is involved.

**Verification failures.** Standalone verification, login and logout-all return the same `InvalidCredentials` error for a password mismatch or an unsupported stored encoding under normal processing. Operational errors such as Argon2 memory allocation failure raise `CredentialsUnavailable`, including during dummy verification. Never count an operational failure as a bad password.

**Limit of proof.** A check without rehash observes committed state at the second lookup. It cannot lock the user through the current read-only function. Even a committed upgrade cannot guarantee future eligibility. Never use the returned UUID alone to issue a session. The [session service](#internal-session-service) retains the original evidence privately through issuance. Separate denial recording remains planned.

## Sessions and concurrency

Generate independent 32-byte secrets with a cryptographically secure generator. Encode safely for transport. Store only a unique SHA-256 digest of each high-entropy secret. Keep session IDs distinct from bearer secrets. Never accept a digest or internal ID as a credential. Generate a fresh token on login and retire any presented valid session being replaced. Do not embed authorization facts.

| Transition | Required behavior |
| --- | --- |
| Login | Serialize issuance on the global user row. Sample database wall time after locks. Exclude expired and revoked sessions. Insert the new session and revoke the oldest previous active sessions needed to keep five, ordered by creation time then UUID. Commit together. |
| Validation | Deny if revoked, ineligible or database time is at or beyond either deadline. Initial idle deadline is creation plus 30 minutes. Absolute deadline is creation plus 8 hours and never moves. No dependency on cleanup. |
| Activity | Only meaningful authorized interaction may extend idle time to the earlier of activity plus 30 minutes and absolute expiry. Guard against stale updates, clock regression, concurrent revocation and revival at expiry. Health probes, polling and passive identity restoration cannot keep a session alive. |
| Logout | Revoke only the presented session and expire its cookie at the same scope. Repetition is harmless. Clear local state even on failure, but never report server revocation on a failed commit. |
| Logout everywhere | Confirm the current password. Under the user lock revoke all prior active sessions. Concurrent logins serialize before or after this action. |
| Password change or reset | Lock user first and recheck the original proof. Consume applicable token, write new verifier, cancel outstanding codes, revoke every session and append evidence in one transaction. A login verified against the old hash cannot commit afterward. |
| Membership or role change | Use fresh database authority on the next operation. Discard stale views. Do not grant rights from cached choices, revoke another hotel's membership or require a global password reset. |

For operations involving multiple record classes, preserve user-before-hotel order and [business row ordering](DATABASE.md#lock-order-and-active-references). Within a user serialize security mutations on the user row, then lock affected code and session rows in deterministic order. Discover candidate IDs before locking and recheck matches under lock. Never hold locks while waiting for human input or delivery. Retry only known aborted, safely repeatable transactions in fresh sessions. On uncertain commit require a fresh check before retrying.

**Revocation boundary.** Requests authorized after a committed revocation must fail. For writes, revalidate the bound session and user in the business transaction after waits and before mutation, including retries. Use a narrow boolean validity function with a server-held session reference, never direct auth-table reads. Do not take user locks out of order or update activity from a read-only report. A report's authorization point is its pinned snapshot. Already authorized in-flight work can finish under its transaction rules. Revocation cannot recall returned data. Test both orderings explicitly.

### Session database interface

[Revision d8b74f213ea6](../backend/alembic/versions/d8b74f213ea6_session_functions.py) extends the [v1.4 authority matrix](#ownership-and-privileges). The parent boolean needs a known internal pair and cannot resolve a digest, create a row, update activity or record logout. Table writes would expose the entire authentication store. The successor keeps all existing grants and adds only the following six migrator-owned SECURITY DEFINER calls to `hotelscope_auth`. There is no standalone audit writer. Every new function fixes search_path to `pg_catalog, pg_temp`, qualifies application objects and loses PUBLIC execution immediately.

| Function and ordered inputs | Result and evidence |
| --- | --- |
| `auth_session_issue(uuid,text,text,bytea,bytea,uuid)` — subject, address, exact verifier, fresh digest, optional previous digest, request | Internal UUID v4 or null. Guarded login timestamps and LOGIN. One SESSION_REVOKE per replaced or evicted row, with REPLACEMENT or CAPACITY, attributed to that session's subject. |
| `auth_session_lookup(bytea)` — digest | Zero or one internal session ID and user ID. Passive, no renewal. |
| `auth_session_credential(bytea)` — digest | Live subject and encoded verifier only for current-password verification without requesting an email. Keep separate from passive lookup. |
| `auth_session_touch(bytea)` — digest | True on authorized caller's explicit renewal of a live session. No authorization decision about the business action itself. |
| `auth_session_logout(bytea,uuid)` — digest, request | True only for the first live logout. One LOGOUT event. |
| `auth_session_logout_all(bytea,uuid,text,uuid)` — digest, subject, exact verifier, request | Rechecks live session and current proof. Retires every unrevoked row for the user, including expired rows. One LOGOUT_ALL event. |

**Private functions.** No runtime EXECUTE on the invoker helpers `auth_window_open(timestamptz,timestamptz,timestamptz,timestamptz)`, `auth_lock_session(bytea,boolean)` or `auth_end_sessions(uuid,text)`. They compare last activity and both deadlines with an observation instant, lock and recheck a live session, and terminate all devices respectively. At the session revision the business role retains only `auth_session_valid(uuid,uuid)` for server-bound session checks. Recheck it after waits and on retries before writes. Keep the pinned report snapshot. See [operator grants](#trusted-account-operations) for the lifecycle successor. See [restricted projections](PERMISSIONS.md#information-boundaries).

**Integration requirements for 4.4B**

1. Reuse the bounded credential machinery internally. Close the first lookup transaction, verify the password and prepare any rehash without holding a connection. Retain the exact original encoding in a short-lived redacted value with the immutable subject and trimmed address. PostgreSQL checks equality using the unique index's lower-case email semantics and the unchanged encoding. Never issue from `VerifiedCredential` alone or attach a newly fetched verifier to an earlier proof. For logout-all verify the session-bound credential and submit the same digest, UUID and encoding. The auth process must establish real password knowledge and enforce the supported encoding policy.
2. Generate a fresh random secret and independent request UUID in the backend. Bind only SHA-256 digests of decoded 32-byte secrets to SQL. Reject malformed transport input, never accept client-provided digests, IDs, encodings or timestamps. SQL enforces digest length and uniqueness. It cannot prove entropy or hashing provenance. Suppress SQL parameters, results, request contents, local variables and exception details. Never persist or log raw secrets.
3. Use one short READ COMMITTED auth transaction per mutation. For login call issue first. If upgrading cost, call `auth_rehash` with the same original evidence and request ID **after** issuance inside that transaction. This preserves cross-account lock order. A same-password upgrade invalidates stale verification without terminating existing sessions. Roll back on any exception, null issuance or non-true required result. Only release a new secret after successful commit. On an uncertain commit discard it and require fresh proof. Record denials separately through a future bounded path.
4. Discovery by immutable digest precedes locks. Lock all involved users in UUID order, including a previous browser identity, then affected unrevoked sessions by user and session UUID. Recheck under locks and sample database wall time after waits. Reject clock regression before last activity. Expiry equality fails. Replace a valid presented session before counting earlier devices. Keep the newest four other active rows plus the new one. No cleanup job, membership grant, remember-me mode or client clock participates. Passive lookup and business validation take no row locks. Call touch only for meaningful authorized interaction, outside business locks.
5. Password changes, resets and suspension operations must lock the user before applicable hotel, code and ordered session locks, revalidate proof and invoke `auth_end_sessions` with PASSWORD_CHANGE, PASSWORD_RESET, SUSPENSION or EMERGENCY in the same transaction as the account mutation, code cancellation and required attributed event. The helper uses at least the last activity instant for revocation. No runtime role has an unrestricted password replacement or suspension setter. Privileged manual SQL bypasses this protocol. A verifier update alone does not revoke a session.

### Authenticated password change

Milestone 4.5C implements AUTH-D09, D12 and D14 for the account owner. No hotel membership is needed. The [browser request](#implemented-request-examples) supplies only the two passwords. The backend derives the subject from the live session credential, verifies the current password without a cost upgrade and applies the [setting policy](#internal-credential-service) to the new password. Verification and hashing use the bounded workers with no database transaction open.

**Equality decision.** After successful confirmation, reject a new password equal to the current password after NFC normalization. Case and whitespace remain significant. Return the same sanitized 422 as other policy failures. Keep the verifier, cookies, sessions and outstanding codes unchanged. Store no password history. A failed current proof returns 401 even if the proposed password would also fail policy. Structural and transport limits apply before confirmation.

[Revision e2a19d3b745c](../backend/alembic/versions/e2a19d3b745c_password_change.py) grants only `hotelscope_auth` the additional `auth_password_change(bytea,uuid,text,text,uuid)` execution on release. This migrator-owned definer function fixes the search path to `pg_catalog, pg_temp`. It takes the bearer digest, session-derived subject, exact verified encoding, fresh current-cost encoding and server request UUID. The backend establishes password knowledge and equality. The database validates encoding shapes and costs, locks the eligible user with the original verifier, then outstanding codes and unrevoked sessions in UUID order. It checks the digest, subject, eligibility and wall-clock deadlines after waits.

In that READ COMMITTED transaction the private `auth_end_sessions` helper revokes all unrevoked devices with reason `PASSWORD_CHANGE`, including the requesting device and expired rows. Install the new verifier, cancel every unused and unrevoked activation and reset code including expired codes, and append one `PASSWORD_CHANGE` success event with the account as both actor and subject. Preserve terminal records and memberships. Any failure rolls back all changes. An earlier login is revoked and a waiting login using the old verifier fails. Existing [business observation boundaries](#business-transaction-authorization) still apply.

Return an empty 204 and clear the same-scope cookie only after confirmed commit. Require fresh login. Errors leave the local cookie alone. A 503 after a lost acknowledgement may follow a committed change. Clear sensitive views and establish fresh state without replaying the mutation.

### Internal session service

Milestone 4.4B implements [SessionService](../backend/app/authentication/sessions.py) for trusted backend callers. Open `session_service()` once per application lifespan as an async context manager. If a [credential service](#internal-credential-service) is already open, construct `SessionService(credentials)` within its lifetime to share the restricted pool and dummy verifier. Each operation owns its transactions and uses a fresh AsyncSession per transaction. The [HTTP adapter](../backend/app/authentication/http.py) owns the FastAPI integration.

| Async call | Result and caller responsibility |
| --- | --- |
| `login(email=..., password=..., previous_secret=None)` | Returns a committed issuance with a request-local `identity`. Pass the previous bearer when present, even across account switches. A malformed value fails closed. A well-formed expired or unknown value replaces nothing. |
| `lookup(secret)` | Returns the session identity or `None`. This passive check never renews a deadline. |
| `touch(secret)` | Returns true for a live renewal. Invoke separately after meaningful authorized interaction, outside business locks. Never call for polling, health checks or passive restoration. |
| `logout(secret)` | Returns no status distinguishing a revocation from an absent, malformed, unknown, expired or already revoked session. Propagate operational failures. The adapter clears the cookie in either case. |
| `logout_all(secret, current_password=...)` | Reads the live session-bound verifier, releases the connection and checks the current password without preparing a cost upgrade. A new transaction revalidates the same digest, subject and exact encoding. Success revokes every unrevoked row for that user. A login serialized afterward survives. |
| `change_password(secret, current_password=..., new_password=...)` | [Confirm and replace](#authenticated-password-change). Returns no secret. A rejected choice raises `PasswordRejected`. |

**Login transaction.** At the lifecycle head, the service closes the `auth_lookup_versioned` transaction before bounded Argon2id verification and any replacement hashing. It carries the trimmed address, immutable subject, suspension count and original verified encoding in a private proof. In a fresh READ COMMITTED transaction, `auth_session_issue_checked` calls the original issuance function to lock both users in order and revalidate the password proof. It also checks current lifecycle eligibility and the suspension count before allowing any effects to commit. Only after successful issuance can `auth_rehash` run with the same original encoding, subject and request UUID. A failed recheck, mandatory event or upgrade rolls back issuance, replacement, eviction and timestamps together. Standalone credential verification retains its separate confirmation path.

**Transport boundary.** Each login draws 32 bytes with `secrets.token_bytes` and encodes them as exactly 43 unpadded base64url characters. Reject any other type, length, alphabet or noncanonical final bits before database use. Only the SHA-256 digest of the decoded bytes identifies the bearer in SQL. The committed result holds a redacted value for one call to `take_secret_for_transport()` by the HTTP adapter. Do not serialize the result, send the secret in JSON or retain it for retries. Python does not guarantee deterministic memory erasure.

**Failure boundary.** Invalid login, logout-all and password-change proofs raise `InvalidCredentials`. Operational failures raise `CredentialsUnavailable` without native exception details. Cancellation propagates. No authentication mutation is automatically retried, including through the business retry helper. Lost commit acknowledgement may leave a committed session, replacement, eviction or logout. Issue no cookie, discard any unreleased secret and require fresh proof. A committed session without a delivered secret still counts toward capacity until revoked or expired.

The frozen identity satisfies [IdentityProvider](../backend/app/business/actors.py) and privately binds the session reference to the authenticated user. Its synchronous method returns only the global UUID. No membership is required to authenticate.

Milestone 4.5A implements the first four routes in the [HTTP contract](#http-contract), including request limits, throttling, origin and CSRF checks, cookie controls, safe error mapping and cache protection. Bounded denial evidence, lifecycle workflows and production review remain outstanding.

### Business transaction authorization

Milestone 4.5B accepts the concrete identity from committed login or passive lookup. A bare UUID, credential proof or object implementing only `current_user_id()` fails authentication. Only the [historical test fixture](../backend/tests/test_business_access.py) substitutes a synthetic principal check. The runtime has no fixture switch. Keep the cookie in the transport adapter and the binding out of business inputs, actors, projections and worker jobs.

The [resolver](../backend/app/business/actors.py) calls `public.auth_session_valid(uuid,uuid)` with the server-held session reference and subject on the **business transaction's own connection** as `hotelscope_app`. It requires a true result. An invalid binding raises `InvalidCredentials`. A failed validity query raises `CredentialsUnavailable` unless a known abort goes to the command retry handler. Membership denials, hidden resources, bad inputs and stale commands retain their [business errors](../backend/app/business/errors.py). There is no direct auth-table query or automatic activity renewal. A future transport may call touch separately only for meaningful authorized interaction outside business locks.

| Path | Observation and authority |
| --- | --- |
| Scoped reads | At READ COMMITTED check the session before the hotel lock and again after acquisition. Load the current membership, role and applicable department, then apply [resource visibility](PERMISSIONS.md) in the scoped queries. Receipt, queue, discussion and inbox reads repeat this on every call. |
| Human commands, replay and locked comparison | Bind the identity to a fresh [session per attempt](../backend/app/business/sessions.py). Membership deactivation also checks it before the target user lock. Follow [business lock order](BUSINESS_LOGIC.md#transactions-and-races). After resource locks, validate the session and require the same live actor, including membership, role and department. Check locked parents, ownership, versions and operation-specific permissions before accepting a change. |
| Reports | Pin the [read-only REPEATABLE READ snapshot](REPORTING.md) at the shared statement timestamp. Validate the session once, resolve the actor and load all evidence within that snapshot. Revocation visibility follows the snapshot. Expiry uses database wall time when the validity function executes. An authorized report may finish after a later logout. A fresh report sees the revocation. |
| Analysis and scheduled work | Manual restart, manager comparison, reconciliation and feedback require human authority. A committed dispatch carries worker ownership. Automatic claim, expiry recovery, retry, scan, dispatch, delivery, scheduled SLA evaluation and explicit synthetic configuration keep their own guards. They never borrow an employee identity. |

**Write boundary.** The hotel lock serializes changes to eligibility under the existing protocol. Session validity takes no user or session row lock. After the pre-mutation check, the transaction flushes all writes and checks the binding again before commit, including after implicit waits. Failure rolls back snapshots, history, assignment details, analysis and deliveries together. The final check concerns the session, since the command itself may close a membership. A concurrent revocation invisible to that last check can still commit before the business commit. Ordinary reads can likewise finish after their authorization point. There is no commit-time revocation barrier.

Only PostgreSQL deadlock and serialization aborts qualify for up to two transient retries. Each attempt repeats authorization and resource checks. On exhaustion, raise the existing business error outside the driver exception handler to keep SQL parameters and session identifiers out of the exception chain. An intake reservation collision retains its separate authorized lookup-only path after rollback. Never replay an uncertain commit or a provider call. See [HS44C-R09 and R10](INTEGRITY_TESTS.md#authenticated-business-checks).

## v1.4 database

**Parent** [v1.3 inventory](DATABASE.md#target-inventory), 19 tables, 241 columns and 13 native enums. The successor adds three tables and one existing-table column. The initial v1.4 target has **22 application tables, 270 columns and 13 native enums**, excluding Alembic metadata. [Revision c47f1a9e62bd](../backend/alembic/versions/c47f1a9e62bd_authentication.py) installs these objects. The [lifecycle revision](DATABASE.md#session-database-infrastructure) adds one nullable column for 271 total. No change to existing primary keys, historical evidence, membership relationships or AI data.

Use the [database conventions](DATABASE.md#column-dictionary) for UUID v4 primary keys, named constraints, UTC-aware PostgreSQL `timestamptz` values, post-lock database instants and guarded timestamps. All fields below are required unless marked nullable. Foreign keys use RESTRICT on deletion and NO ACTION on update. Never cascade security evidence. Constrain codes with named checks and explicit null handling. No runtime physical deletion.

**Enforcement in 4.2A.** PostgreSQL checks row shapes, finite instants, digest sizes and uniqueness, scoped references and outstanding-token uniqueness. Session revocation cannot precede last activity. Triggers preserve first activation, immutable session and token fields, forward activity within the previous idle window, terminal states and append-only security events. Runtime roles have no direct writes to these tables. `operator_ref` is a non-secret UUID. See the migration for exact event, outcome, reason and attribution checks.

The database cannot establish randomness, hashing provenance, human authority or event truth. The [session successor](#session-database-interface) implements the session mutations, wall-time rules, cap and success evidence. The [internal service](#internal-session-service) implements secure generation, verification and session orchestration. See the [redemption workflow](#trusted-account-operations).

### users

Append nullable `activated_at timestamptz` with no default. Check null or at least `created_at`. Allow first assignment only in a guarded activation or authorized provisioning operation. Never clear or rewrite it upon reset, suspension or restoration. Do not require an active row to have a timestamp in the database because legacy active rows must survive unchanged. Enforce login eligibility separately. Keep the existing mandatory `password_hash` and unique `lower(email)` index. See [legacy handling](#legacy-users).

### auth_sessions

| Columns | Types and rules |
| --- | --- |
| `id`, `user_id` | UUID primary key and immutable FK to `users.id` |
| `token_digest` | Immutable unique `bytea` of exactly 32 bytes |
| `created_at`, `last_seen_at`, `idle_expires_at`, `absolute_expires_at` | Finite instants. Creation ≤ last seen < idle deadline ≤ absolute deadline. Absolute deadline equals creation plus 8 hours. Idle deadline cannot exceed last seen plus 30 minutes. |
| `revoked_at`, `revocation_reason` | Nullable instant and bounded code, present together. Revocation at or after creation. Set once for logout, logout-all, replacement, capacity, password change, reset, suspension, emergency or restore. |

Use the unique digest index for lookup, a partial B-tree on `(user_id, created_at, id)` for unrevoked sessions and an index on `idle_expires_at` for bounded expiry scans. Check time at use. An unrevoked row may already be expired. A row check cannot enforce the five-session limit.

### auth_tokens

| Columns | Types and rules |
| --- | --- |
| `id`, `user_id` | UUID primary key and immutable FK to `users.id` |
| `purpose`, `token_digest` | Constrained `ACTIVATION`, `PASSWORD_RESET` or `SUSPENDED_RESET` code and immutable unique 32-byte `bytea` digest |
| `created_at`, `expires_at` | Finite instants with expiry strictly after creation |
| `used_at`, `revoked_at` | Nullable finite instants at or after creation. Mutually exclusive, set once. Use must precede expiry. |

Add a unique partial index on `(user_id, purpose)` where both terminal timestamps are null, plus an expiry index. Revoke any outstanding predecessor, even if expired, before issuing a replacement under the user lock. Approved lifetimes are 24 hours for activation and 15 minutes for both recovery and suspended replacement. Deliver the raw code privately once after commit. On lost delivery issue a replacement. Never send it through URLs, logs or the hotel inbox.

Bind redemption to the intended purpose and user. Recheck status, digest, expiry and unused state after locking. Require exactly one successful conditional update. Failure rolls back all related changes. A recovery token cannot activate an account. A suspended account cannot be re-enabled by a previously issued code. See [OWASP recovery guidance](https://cheatsheetseries.owasp.org/cheatsheets/Forgot_Password_Cheat_Sheet.html).

### auth_events

| Columns | Types and rules |
| --- | --- |
| `lifecycle_order` | Nullable bigint added in 4.6C.1. Unique within the subject when present. See [administrative ordering](#administrative-ordering). |
| `id`, `occurred_at`, `request_id` | UUID primary key, finite event instant and non-secret server-generated UUID correlation ID |
| `event_type`, `outcome`, `reason_code` | Bounded allowlisted codes. Outcome is success, denial or failure. Reason is nullable. No free-text payload. |
| `subject_user_id`, `actor_user_id`, `operator_ref` | Nullable user UUID FKs and nullable non-secret operator reference. Distinguish affected identity from acting identity. Attribute privileged actions to the verified actor or operator. Allow unknown login subjects. |
| `hotel_id`, `membership_id` | Nullable UUIDs. FK to `hotels.id` and composite FK to `hotel_memberships(hotel_id, id)`. Require a hotel whenever a membership is supplied. |

Index `(subject_user_id, occurred_at DESC)` and `occurred_at` for investigation. Enforce event-specific actor and scope requirements. Include login outcomes, throttling, logout, revocation, code issuance and use, activation, password changes, suspension, membership changes, bootstrap and emergency recovery. Keep authentication events separate from complaint history. Commit required success evidence with the mutation. Persist denials through a separate bounded path after rollback. A failed audit write must never grant access or turn a rejection into success.

Retain synthetic records until the dedicated disposable environment is retired. Do not retain raw credentials, token digests in event payloads, request bodies, guest text, raw IP or user-agent histories by default. Restrict evidence inspection to trusted operators. No production purge policy is implied.

### Ownership and privileges

**Released database interface in 4.2A**. The application keeps its v1.3 table rights. Authentication and operator logins have CONNECT and schema USAGE but no direct table, column, sequence or type grants on application objects. None of these three login roles receives grant options, role memberships, TEMP or CREATE. Only these exact routine permissions are released.

| Caller | Function | Effect |
| --- | --- | --- |
| `hotelscope_auth` | `auth_lookup(text)` | One case-insensitive email lookup. Returns only UUID and encoded verifier for an activated, active, undeleted account. |
| `hotelscope_auth` | `auth_rehash(uuid,text,text,uuid)` | Lock eligible account, compare existing encoding, conditionally replace it and append REHASH evidence. Returns boolean. This trusts the credential service to establish same-password proof. |
| `hotelscope_operator` | `auth_create_pending(uuid,text,text,text,text,uuid,uuid)` | Create an inactive account with a caller-supplied unusable Argon2id verifier and append ACCOUNT_CREATE evidence. Returns the new UUID. No activation or hotel grant. |
| `hotelscope_app` | `auth_session_valid(uuid,uuid)` | Read-only boolean for internal session ID and subject. Checks eligibility, revocation and deadlines. Never authenticates a raw cookie. |
| Trigger invocation only | `auth_guard_transition()` | Invoker rights, four triggers. No runtime EXECUTE. |

All five functions are migrator-owned, with `pg_catalog, pg_temp` search path and qualified relations. The four callable functions need definer authority to avoid direct table grants. Credential writes accept bounded Argon2id-shaped encodings only. Structural checks do not validate cost, salt randomness or actual password knowledge. Never pass plaintext. The trusted credential process can look up individual verifiers and request rehashes, so it remains security-sensitive. At `c47f1a9e62bd` no password reset, session creation, token issuance, standalone audit writer or administrative browsing privilege is granted. The [session successor](#session-database-interface) adds only the session calls listed above. The [4.5C successor](#authenticated-password-change) adds only the restricted password-change call.

**Target responsibilities across Milestone 4** follow. Expand the interface only with reviewed, separately tested service operations.

| Principal | Proposed effective authority |
| --- | --- |
| Database administrator or verified schema owner | Provision independent logins, validate role attributes and manage schema access. Credentials confined to setup and recovery. |
| `hotelscope_migrator` | Own migrated tables, indexes, functions and Alembic metadata. Run synchronous migrations only. Owning objects does not imply ownership of `public`. |
| `hotelscope_app` | Preserve v1.3 grants including only `id, first_name, last_name, is_active, deleted_at` reads and `updated_at` update on users. No direct reads of activation, email, hash, sessions, tokens or audit. Only narrow execution for session validity, scoped enrollment and local membership evidence. |
| `hotelscope_auth` | Separate restricted SQLAlchemy engine in FastAPI. Execute only approved credential and session operations. No direct user credential SELECT or UPDATE, account administration, business records, membership writes or audit browsing. |
| Trusted operator login | Separate tool-only credentials, scoped execution for verified account creation, code issuance, suspension, bootstrap, recovery and evidence inspection. No arbitrary hash export, DDL or general business administration. Never mounted into the web runtime. |

Use explicit function signatures and a caller allowlist. Proposed operations follow these boundaries.

- **Credential lookup** returns at most one matching ID, verifier and necessary eligibility facts by normalized email or authenticated subject to the auth path only. No listing or arbitrary projection. The backend verifies plaintext locally. Never send plaintext passwords to SQL.
- **Credential mutation** accepts encoded verifiers only through purpose-specific activation, successful rehash, password change and reset operations. Bind each to current state and appropriate proof. No unrestricted setter. The backend is trusted to verify passwords. A scoped database function cannot establish that a human supplied a valid password by itself.
- **Session operations** validate the digest, bind the subject, issue, touch, evict or revoke with the checks above. The business validity check returns only a boolean for the server-bound pair and must work in a read-only snapshot. No cross-user session directory.
- **Operator and audit operations** enforce permitted transitions and structured attribution. Local membership evidence must use the same transaction as the business mutation. Never approximate atomicity with two independent engine commits. Use one authorized transaction per unit, including global suspension and session revocation.

Prefer invoker rights wherever sufficient. For necessary `SECURITY DEFINER` operations use a verified non-superuser owner, fixed trusted search path (`pg_catalog` first, `pg_temp` last), qualified objects, static SQL and validated parameters. Revoke default PUBLIC execution in the creation transaction. In 4.2A even the intended callers must wait until the schema owner completes the exact signature grants in the release transaction. This also protects staged databases where PUBLIC already conveys USAGE. Check overloads, effective rights, inherited privileges, default ACLs and owner drift. No runtime CREATE, TEMP, role inheritance, grant options, Alembic access, TRUNCATE or DELETE. See [PostgreSQL function security](https://www.postgresql.org/docs/17/sql-createfunction.html) and [privilege rules](https://www.postgresql.org/docs/17/ddl-priv.html).

Separate engines limit accidental access. They share a FastAPI process, so full process compromise remains a risk. Restrict secrets to necessary services, hide SQL parameters and keep the independent health engine and [business role guard](../backend/app/business/sessions.py).

## Migration and recovery

The [initial revision](../backend/alembic/versions/a137d82f0c49_initial_schema.py) and [v1.3 revision](../backend/alembic/versions/b83c29e41f06_database_v13.py) remain unchanged. The latter checks the exact public schema ACL, role attributes, grants, owners, catalog and dependencies. Even an additional direct USAGE entry can fail that check. Preserve both historical online and offline guards, including on reinstallation.

1. **Fresh database.** Use the existing [provisioner](../backend/provision.py) contract and only historical object and schema grants. Run the unmodified chain `base → a137d82f0c49 → b83c29e41f06` explicitly. Stop at v1.3 before the new privilege phase. Never pregrant schema access to future roles or install v1.4 objects in startup or parent migrations.
2. **Populated v1.3.** Confirm database, owner, head, expected grants and [catalog compatibility](DATABASE.md#migration-and-compatibility). Pause all writers, drain connections, take a private backup and rehearse [restore into a separate database](../README.md#restore-a-backup). Preserve historical values and compare counts and IDs. Do not rerun the parent upgrade or stamp past drift.
3. **Common preparation.** With writers excluded, a restricted setup step under administrator authority creates or validates independent auth and operator logins with distinct credentials. Grant only CONNECT at this stage. Check effective rights through PUBLIC too. Do not rotate existing secrets or change parent schema, table, function or default ACLs. Verify the actual schema owner, including `pg_database_owner` where applicable. Stop on unexpected rights.
4. **Successor transaction.** As migrator verify the exact parent state again before changes, including historical definitions, ACLs and dependencies. Add the column, tables, constraints, indexes and restricted functions, revoke defaults and remove PUBLIC execution and keep all runtime execution disabled, even if PUBLIC conveys schema USAGE. Verify target definitions, legacy nulls, grants and preservation before committing the revision. No account seeds, inferred activations or credential conversions.
5. **Schema-owner completion.** After the successor commits, the verified schema owner or authorized administrator grants required `public` USAGE to the new logins where needed, never CREATE. Check effective access even where PUBLIC already conveys USAGE. In the same transaction the administrator assumes the migrator role for the exact execution grants (four at the parent, ten at the session revision, eleven at password change, fifteen at the account-code revision, twenty-three at administration and twenty-six at the lifecycle head), resets role for both direct schema USAGE grants and rechecks the released state as migrator. The migrator must not grant privileges it lacks. Keep this phase separate, repeatable and gated on the successor. Repeated provisioning must preserve the correct phase for the installed revision.
6. **Release gate.** Independently check catalog, role denials, function ownership and execution, unfiltered Alembic parity, current revision and head, preserved data and database login paths on disposable PostgreSQL 17. Verify legacy manager recovery before enabling users. No automatic migration on application startup.

**4.4A upgrade.** Under writer exclusion the session revision verifies the full staged or released parent and preserves that phase. A released parent already has schema USAGE. The migrator can grant the six additional executions atomically. A staged parent receives none until release. The provisioner selects the frozen inventory by locked revision for release, verify, detach and recovery. On a disposable seed-only copy, detach before downgrading to `c47f1a9e62bd`. That leaves staged v1.4. Release it again or continue the guarded historical reversal. See [commands](../README.md#upgrade-to-v14).

**4.5C upgrade.** The password-change revision preserves the staged or released phase of the session revision. Only a released database gains the additional execution immediately. Detach a verified disposable seed-only installation before reversing to staged `d8b74f213ea6`. The downgrade drops only the new function with RESTRICT and rechecks the parent.

**4.6C.1 upgrade.** The [lifecycle revision](DATABASE.md#session-database-infrastructure) preserves the release phase and every historical row. Review [existing histories](#administrative-ordering) before enabling access. Keep the backend and operator paired with the released head.

**4.6B upgrade.** The [administration successor](DATABASE.md#session-database-infrastructure) extends account codes. It preserves staged and released execution rights and supports only detached seed-only reversal.

**4.6A upgrade.** The lifecycle successor preserves both phases, checks all three archive forms and permits only detached seed-only reversal to the password-change revision. See [upgrade instructions](../README.md#upgrade-to-v14).

**Failure and reversal.** A failed successor transaction leaves v1.3 intact. Cluster logins and schema-owner actions have separate transaction boundaries. On a failed post-commit grant check, keep authentication and writers stopped, inspect actual revision and ACLs and repair that phase. Never assume automatic rollback of external grants. Prefer forward repair or approved restore for populated systems.

**Credential validation.** Prepare, release, verify and detach require five distinct nonempty passwords. Check actual SCRAM login, session user, current role and database for the administrator and every existing login. Only prepare can create missing authentication or operator logins. No phase rotates existing secrets. A connection error, unsafe role or inconsistent phase aborts the transaction. Never log supplied secrets.

**Operational sequence.** Follow the [PowerShell and macOS commands](../README.md#upgrade-to-v14). The provision job accepts `prepare` on v1.3 and `release` or `verify` on v1.4. The normal setup command verifies an existing release. Partial or excessive grants stop setup. For a disposable seed-only reversal, stop writers and run `docker compose run --rm --no-deps provision python provision.py detach` before `docker compose run --rm --no-deps migrate downgrade b83c29e41f06`. Detach validates catalog and seeds before atomically withdrawing both execution and direct schema grants. The migrator independently locks and rechecks everything before destructive DDL. Prepared logins and CONNECT remain. If reversal aborts while detached, check the revision and either retry or release v1.4 again. Never point these commands at development data for testing.

Only permit a guarded reverse on a verified compatible seed-only disposable database. Preflight all data, dependencies and ACLs before changes. Coordinate schema-owner removal of exactly the new grants and migrator reversal under writer exclusion. Recheck the original v1.3 ACLs, definitions and seeds before invoking any historical downgrade. Stop on unexpected drift or partial failure and reconcile the recorded phase. Do not drop shared cluster roles or discard populated security evidence.

### Restored credentials

Follow the [same-cluster restoration procedure](../README.md#logical-recovery-for-v13-and-v14) with writers excluded. A custom archive carries database objects and historical evidence. It does not establish the freshness of authorization, passwords, session secrets or code redemption. Keep the destination private until the administrator has verified its owner, archived phase, [catalog](DATABASE.md#logical-archive-equivalence) and privilege contract.

The recovery command checks existing cluster credentials through the configured source while the new database denies non-owner connections. Under exclusive locks, it verifies the expected v1.3, staged v1.4 or released v1.4 state, including the session successor at its own revision. The v1.3 path prepares the two new logins and leaves the historical data unchanged. All v1.4 recovery paths require the trusted operator's non-secret UUID. They preserve the recorded release phase and perform these actions in the same transaction as the target CONNECT grants.

- Revoke all unrevoked sessions, even if expired, using reason `RESTORE` and a time no earlier than last activity. Append one successful `SESSION_REVOKE` event per affected user with that reason, operator and a common request ID.
- At the administration and lifecycle revisions record an unscoped ENROLLMENT cancellation with reason RESTORE and the original request UUID for each unspent referral. Never recover referral authority from a backup.
- Revoke every unused, unrevoked activation, password-reset and suspended replacement token, including expired predecessors. Use a time no earlier than creation. Preserve used tokens, prior revocations, existing event records and all user verifiers and activation values.
- On failure roll back all changes and leave the target closed. On success independently verify logins against the copy. A second recovery of an already opened database is refused.

This prevents an old backup from making a formerly revoked session or spent token usable again. Keep clients offline until later suspensions, credential replacements and membership changes have been reconciled with trusted records. Require operator-assisted recovery where freshness is uncertain. Neither catalog verification nor the operator UUID authenticates the human operator.

## Trusted account operations

Milestone 4.6A implements global creation and operator-assisted codes. Use a trusted, access-controlled workstation and a private, unrecorded terminal. Verify the Docker context, project, configured database and [released revision](../README.md#verify-and-resume) first. The administrator provisions a separate SCRAM login. The [operator job](../backend/app/authentication/operator.py) receives only its own database secret and target settings. It verifies the database, session user and current role through the provisioning connection helper. Docker administrators can access container secrets and terminal streams. Limit that access, disable terminal capture and database parameter logging and keep private settings out of source control.

The deployment must authenticate the human operator separately, authorize the task and map that person to an accountable non-secret UUID. The CLI asks for that UUID for attribution. Anyone with the tool credential can assert a label. This demo has no independent human identity provider or production clearance. Independently verify the person, email and employee UUID against trusted records before creation or delivery. Never accept knowledge of an email or prior code as sufficient verification.

From the repository root in PowerShell or macOS, build the job and select one operation at a time. Keep the default interactive terminal. Do not pipe, redirect, log, record or pass sensitive values as arguments.

```sh
docker compose build operator
docker compose run --rm --no-deps operator create
docker compose run --rm --no-deps operator activation
docker compose run --rm --no-deps operator recovery
docker compose run --rm --no-deps operator receipt
```

1. For creation enter the verified operator UUID, employee email and names. Check the displayed target and confirm by typing the requested action and trimmed address. Record the employee and request UUIDs privately. The existing pending function reserves the case-insensitive address and writes ACCOUNT_CREATE with the creation timestamp. The tool supplies an Argon2id verifier of a discarded random secret. No membership, password delivery, activation or session follows.
2. For issuance enter the operator and employee UUIDs, confirm the action and employee UUID, and privately deliver the single displayed code only to the verified employee. Repeat the same command for replacement. The job disables Docker logging. It prints the code only after successful commit. Clear terminal history and scrollback securely. No automated email or hotel notifications.
3. On failure or lost acknowledgement stop and investigate. Use receipt with the original operator, employee and request UUIDs. It reports only the matching successful action. A receipt says nothing about current usability. A missing receipt cannot disprove a still-running commit. Never replay automatically. If delivery was lost, verify the outcome and person before issuing a replacement. There is no code retrieval.

**Database boundary.** The [lifecycle migration](DATABASE.md#session-database-infrastructure) adds the following migrator-owned routines with fixed search paths. The four definer calls have exclusive runtime callers. The private invoker has none.

| Caller | Signature | Contract |
| --- | --- | --- |
| Operator | `auth_code_issue(uuid,text,bytea,uuid,uuid)` | Subject, purpose, digest, operator and request UUID. Lock user first, validate authority, lock and revoke outstanding same-purpose predecessors and record the new grant and attributed ACTIVATION_ISSUE or RESET_ISSUE together. Limit successful issuance to five per subject per rolling 15 minutes for activation and separately five for password resets, including suspended replacement. |
| Operator | `auth_operator_receipt(uuid,uuid,uuid)` | Subject, operator and original request UUID. Return only the matching creation, issue or administrative event type. |
| Authentication | `auth_code_proof(bytea,text)` | Digest and purpose. Return an internal comparison value binding the current grant, user, email, verifier and successful issue event. No public validation route. |
| Authentication | `auth_code_redeem(bytea,text,bytea,text,uuid)` | Digest, purpose, comparison value, new encoded verifier and fresh request UUID. Recheck and commit a single transition. |
| Private | `auth_code_eligible(uuid,text)` | Check subject and purpose against current account and history. |

Only a new inactive, undeleted identity with null activation and last login, exactly one matching attributed creation, no other successful history except activation issuance, no sessions and no membership history may activate. This conservative rule rejects even closed memberships. Legacy enrollment, reinstatement, membership administration, bootstrap, suspension tooling and manager protection remain outside 4.6A. Recovery requires an active, activated, undeleted identity without an unresolved suspension. Zero hotels are allowed.

Use independent 32-byte secrets and the session codec for canonical unpadded Base64URL and SHA-256 of decoded bytes. Token and request UUIDs are separate. New tokens share their internal UUID with the exact issue event. Match subject, purpose, reason and creation instant too. Pre-upgrade ordinary grants retain their original timestamp match and supersession checks. Any subsequent ordered invalidation takes precedence. Check [lifetimes](#auth_tokens), terminal state and superseding evidence. Finish the short proof transaction before bounded password hashing. Under READ COMMITTED lock the user, outstanding codes in UUID order and, for reset, unrevoked sessions in UUID order. Repeat the proof after waits and require database time strictly before expiry on consumption. All eligibility writers must follow the existing user-first lock protocol.

Consume once, install the verifier, cancel all other outstanding codes and record the subject and request on ACTIVATION or PASSWORD_RESET in one transaction. Activation sets first activation and enables the identity. Reset preserves first activation, invokes the private session revoker even for expired devices and leaves memberships intact. Apply the existing new-password policy without comparing a forgotten password or storing history. Neither path issues a session.

## Hotel and account administration

This checkout requires released `b71c49e60ad2`, including for password login. Keep the tool and server on the same revision. The seven [browser routes](#http-contract) are unchanged. Use the [private terminal and verification rules](#trusted-account-operations) for every operator action below. Record the non-secret request UUID before confirmation. Check an uncertain outcome with `receipt` using the original operator, subject and request. No automatic retry or secret retrieval.

```sh
docker compose run --rm --no-deps operator bootstrap
docker compose run --rm --no-deps operator recover-hotel
docker compose run --rm --no-deps operator refer
docker compose run --rm --no-deps operator suspend
docker compose run --rm --no-deps operator emergency-suspend
docker compose run --rm --no-deps operator compromise
docker compose run --rm --no-deps operator replacement
docker compose run --rm --no-deps operator reinstate
```

### Hotel authority

- Independently verify employee and hotel UUIDs, current role history and absence of eligible managers. Bootstrap expects zero historical HOTEL_MANAGER rows. For recovery enter the verified positive count of all such rows, including closed jobs. Confirm the action, employee, hotel, zero eligible managers and expected history. A concurrent grant invalidates the expectation. Both paths require an active hotel, an eligible activated account and **no active local membership**.
- If the intended candidate has any active local job, choose a different eligible person. Operators cannot close, replace or promote an existing membership, even when the employee has no assigned or frozen work. A closed local job does not disqualify a candidate. Recovery creates a fresh department-free HOTEL_MANAGER membership and preserves every historical row.
- **If nobody qualifies, stop recovery and escalate for explicit operational intervention.** Leave the hotel without a manager until a suitable candidate has been independently verified. Do not bypass the check through manual changes to memberships or credentials. After recovery the authenticated manager can use ordinary replacement, including frozen-work settlement, assignment repair and historical attribution.
- For a new identity complete account creation and employee activation **before** referral. Never auto-enroll legacy accounts. For an existing eligible person keep the password and unrelated jobs. The operator uses `refer` only after verifying the person and intended hotel. Privately provide the one-time referral to the authorized local manager. The 32-byte random value uses the code transport format. The database derives the ENROLLMENT event UUID from the hotel UUID and referral digest (122 bits after UUID formatting), records the person, hotel, operator and an independent request UUID, and stores no bearer. A receipt cannot authorize enrollment.
- A referral expires after 24 hours. Reissue supersedes older referrals for that hotel. Consumption, suspension, restoration, local membership changes and logical recovery invalidate earlier authority. Allow five committed referrals per person across hotels in a rolling 15 minutes. Count only successful ENROLLMENT with a hotel, no membership and no reason. A reissue spends another slot. Consumption, suspension and restoration do not refund it. Reconciliation, logical recovery, rejected attempts and rollbacks spend none. Count events strictly newer than the window start, including future-dated issues during clock regression. Activation and reset limits are independent.
- [MembershipService](../backend/app/business/memberships.py) accepts the committed session adapter. Call `enroll` with `hotel_id`, `role`, optional `department_id` and exactly one of `referral` or `email`. A verified successful grant returns a fresh membership UUID. An address is never looked up, attached, logged or queued. For **every** unresolved result (`None`), tell the caller “Contact the trusted operator privately for verification.” Use the same handoff for new, pending, suspended and existing identities. There is no public endpoint, email sender or automated operator queue.
- Call `replace` with the expected current `membership_id`, hotel, role, applicable department and nonblank `reason`. Call `close` with hotel, membership and reason. The only actor is a current HOTEL_MANAGER in this hotel. A manager has no department. The three other roles require an active same-hotel department. No in-place role edits, duplicate active jobs, no-op replacements or inheritance of membership-specific rights. Re-employment requires another referral. Both independent decisions continue to compare user identities.
- [DeactivationService](../backend/app/business/deactivation.py) retains its explicit `emergency=true` exception. Planned commands use the same locked repair, evidence, pending-work, SLA and delivery path. Settle frozen assignments first. Replacement flushes closure before insertion and evaluates notices against the new roster. Both employment records share the request UUID through MEMBERSHIP_CLOSE and MEMBERSHIP_REPLACE. Local emergencies record MEMBERSHIP_EMERGENCY. They can remove the last manager without disabling the global account.

### Global access and review

- `suspend` requires local managers to settle pending assignments and clear live ownership first, including retained ownership on closed jobs. Keep a different usable manager in every affected active hotel. Local cleanup and global suspension are separate authorized commands. A concurrent assignment or manager change is checked again. No partial hotel-by-hotel suspension.
- `emergency-suspend` can remove the final manager and does not consult complaint evidence. Preserve work for local investigation. Both modes disable login, revoke unrevoked sessions and unused codes including expired ones, and append operator-attributed SUSPENSION. Repeat suspension of inactive and pending identities still revokes outstanding proofs. Neither activation nor reset is a way around suspension. Deleted identities are excluded.
- For `reinstate`, independently verify the employee, email reservation, latest suspension request, credential safety, security restrictions and each retained job against trusted records. Review disputed and frozen work with authorized local managers. **If compromise is suspected, declare it before review.** Reinstatement preserves the current verifier and refuses an outstanding replacement requirement. Close rejected jobs locally and reconcile outstanding ownership first. A managerless hotel can require trusted recovery for cleanup.
- Enter all individually approved active membership UUIDs separated by commas, or explicitly enter `none`. Confirm the exact list with the subject and suspension request. Under lock, the set must match exactly, without duplicates. Revalidate every role, hotel, department and the resulting account, including the supported verifier format. Require no outstanding live assignments, sessions or codes. A membership change makes an earlier list stale. Missing, ineligible or rejected jobs block the entire operation until reconciled. Retain only explicitly approved active identities. Write one scoped ENROLLMENT with reason RESTORE per job and a RESTORATION under the same request and operator. Closed jobs remain closed. Preserve first activation and require fresh login. No automatic activation, account undelete or pending/legacy reinstatement.

### Suspended credential replacement

1. Select `compromise` after independent verification of the incident, operator and employee. Confirm the subject UUID. This is an emergency suspension, including when the employee was already suspended. It revokes sessions and outstanding codes and records an attributed SUSPENSION with reason COMPROMISE. Retain the new suspension request UUID privately. Ordinary planned and emergency suspension do not declare compromise. No text field establishes or clears the requirement.
2. For a previously activated, undeleted employee, independently verify identity, email, employment records and a safe private delivery channel. Select `replacement`, enter the employee and current suspension request UUIDs and confirm both. A stale reference fails. Deliver the single displayed code privately after commit using the [terminal rules](#trusted-account-operations). Use the original request and operator for a receipt after uncertainty. A receipt confirms the event type only. Reverify before reissue. Pending and legacy identities remain subject to activation rules.
3. The employee uses the existing [password reset request](#activation-and-reset-requests) privately. Never collect their password. The server distinguishes the stored SUSPENDED_RESET purpose from ordinary PASSWORD_RESET. It binds the proof to that grant, issue event, identity, email and current verifier. Only the authentication worker with a live special code can retrieve the suspended verifier for comparison. Outside transactions, enforce the usual policy and reject the same NFC-normalized credential by Argon2 verification, including when a new salt would change the encoding. Reject unsupported verifier formats and escalate for independent investigation. Recheck proof, eligibility and expiry under lock. A failed check or mandatory write leaves the requirement intact.
4. RESET_ISSUE and PASSWORD_RESET with reason COMPROMISE distinguish private issuance and completed replacement. In [subject order](#administrative-ordering), a declaration requires a later successful special reset. Ordinary recovery and issuance alone cannot satisfy it. A repeat suspension cancels every earlier outstanding grant and changes the review reference. An unsatisfied requirement survives it. A new declaration after completion requires another replacement. Redemption changes the verifier and invalidates outstanding credentials atomically. It preserves activation, suspension and employment, creates no session and grants no access.
5. Complete the separate [employment and security review](#global-access-and-review), then explicitly reinstate against the current suspension and approved active membership set. Require fresh login. No closed job, revoked session or spent code returns.

### Administrative ordering

Under the subject lock, a trigger allocates the next per-user number to each successful suspension, restoration, enrollment, hotel or membership change, code issue, password change and reset. Logical recovery holds exclusive locks. A unique partial index protects the numbers. Aborted events have no effect. Wall time governs expiry, issuance windows and audit instants. Equal or backward timestamps cannot choose a different review. The latest ordered suspension or restoration determines state. A later transition invalidates earlier referrals across all hotels. A later scoped event also invalidates earlier referrals for that hotel. Matching consumption or cancellation request IDs remain terminal. Checked login and standalone confirmation separately retain the count of all successful suspensions, including legacy rows.

Upgrade leaves historical orders null. A single attributed legacy suspension without a restoration can still be reviewed for an inactive employee. Multiple unordered transitions on an inactive account require a fresh, verified suspension before review. Active accounts with no lifecycle history remain eligible. For already active resolved histories require distinct requests and instants, valid attribution and reasons, equal suspension and restoration counts, and enough strictly earlier suspensions for each legacy restoration. This checks consistency with the old restoration rule without selecting an old review. Extra suspensions could hide a superseded approval. Disputed histories fail closed even for existing sessions, password verification and referral issuance. Reconcile them under writer exclusion with a fresh suspension, any required replacement and explicit review before restoring access. Never assign a historical order by sorting UUIDs or timestamps. All pre-upgrade referrals require reissue because their order relative to other authority cannot be proved. Historical issuances still count in the time window.

### Restricted administration functions

| Caller | Functions and responsibility |
| --- | --- |
| Operator | `auth_grant_manager(uuid,uuid,integer,uuid,uuid)` checks the expected history and absence of usable managers. `auth_refer(uuid,uuid,bytea,uuid,uuid)` records a verified referral. |
| Operator | `auth_compromise(uuid,uuid,uuid)` declares compromise and suspends. `auth_replacement_issue(uuid,uuid,bytea,uuid,uuid)` requires the current suspension request and an outstanding requirement. |
| Authentication | `auth_replacement_credential(bytea)` returns the internal proof and prior verifier only for a live suspended replacement grant. |
| Private | `auth_order_event()` numbers lifecycle evidence. `auth_current_suspension(uuid)` resolves the review reference. `auth_replacement_required(uuid)` checks outstanding declarations. `auth_apply_suspension(uuid,boolean,uuid,uuid,boolean)` and `auth_issue_grant(uuid,text,bytea,uuid,uuid,uuid)` implement the locked transitions. |
| Operator | `auth_suspend(uuid,boolean,uuid,uuid)` chooses planned or emergency. `auth_reinstate(uuid,uuid,uuid[],uuid,uuid)` checks the suspension request and approved membership list. The existing receipt also recognizes administrative successes. |
| Business | `auth_enroll(uuid,uuid,uuid,bytea,text,uuid)` resolves only a scoped referral with a live manager session. `auth_membership_event(uuid,uuid,uuid,boolean,uuid)` requires the rows changed by this transaction, checks resulting authority and records closure and replacement evidence on the business connection. |
| Authentication | `auth_lookup_versioned(text)` adds the successful suspension count to the private proof. `auth_session_issue_checked(uuid,text,text,bytea,bytea,uuid,bigint)` checks the count after ordered issuance locks and rolls back stale issuance even after reinstatement. |
| Private | `auth_usable(uuid)` checks activation, enabled and undeleted state, suspension evidence and supported verifier shape. `auth_manager_count(uuid,uuid)` counts distinct usable managers excluding an optional subject. `auth_unsettled(uuid)` checks live assignments. `auth_referral_key(uuid,bytea)` derives the scoped event identifier. |

Human writers pre-scope immutable IDs under authenticated authority, lock affected users in UUID order and take exclusive hotel locks from the outset. Global operations discover all affected hotels only after the user lock and lock them in order. Use fresh READ COMMITTED evidence after waits. Domain locks follow the [business order](BUSINESS_LOGIC.md#transactions-and-races). Apply the existing [retry and final session checks](#business-transaction-authorization). The shared business login still relies on trusted backend code to authorize its existing table writes. Manual privileged SQL is outside this protocol. No operator prompt or password processing runs under these locks.

## HTTP contract

Milestone 4.5A implements login, me, logout and logout-all. Milestone 4.5C adds [password change](#authenticated-password-change). Milestone 4.6A implements activation and reset. The browser paths use the existing [Vite proxy](../frontend/vite.config.ts). It removes `/api` before forwarding to FastAPI. Require bounded, strict JSON objects for POST, including `{}` where no fields are needed. Send `Cache-Control: no-store` on authentication responses. No secrets in paths or query parameters.

Milestone 4.5A.1 applies `no-store` across the authentication namespace, including framework 404 and 405 responses. Trailing slashes return 404 without a redirect. This prevents a POST from being resent outside the browser's `/api` prefix. GET me rejects the first nonempty body chunk with 422 before a session lookup, even without a declared length. It never renews activity or changes the cookie.

**Logout during an outage.** With a configured browser origin, FastAPI checks the scheme, Host, origin, fetch metadata, custom header, JSON media type, empty object and unambiguous cookie before attempting local cleanup. A live session still requires its own CSRF proof. If credential initialization, lookup or revocation fails operationally, an admitted logout expires the local cookie and returns 503. The server session may remain live. Clear sensitive views and never assume server revocation or automatically replay the request. With no configured browser origin there is no trusted cookie scope and no cookie is cleared. Duplicate session cookies return 401 without choosing a bearer or deleting a cookie. Clear the conflicting site cookies locally before signing in again.

**Frontend contract (HS45A-R10).** The written examples and HTTP tests define the browser contract. Generated OpenAPI currently lists the routes but does not fully describe manually parsed inputs, projections or errors. Machine-readable frontend contract testing is deferred until a frontend integration adopts such a contract.

**React session ordering (HS47A-F01).** The [account coordinator](../frontend/src/auth.ts) accepts only the latest request it started. Window focus and the one-minute timer use passive identity reads. Logout and unmount invalidate earlier results immediately. A failed current read clears the in-memory identity, memberships and CSRF proof together. The UI distinguishes a missing session from unavailable verification and warns when logout is unconfirmed. [Lifecycle tests](../frontend/tests/session.test.mjs) control response order without a live backend.

| Browser request | Required input and protection | Successful response |
| --- | --- | --- |
| POST `/api/auth/login` | `email` and `password`, pre-authentication origin and header protections | 200, fresh session cookie and the same limited identity representation as `me` |
| GET `/api/auth/me` | Valid cookie, safe read without idle renewal | 200, own `user_id`, display name, eligible `hotels` and session-bound `csrf_token` |
| POST `/api/auth/logout` | Empty object, origin and custom header, CSRF proof for a live session | 204, revoke current session and clear cookie. Already absent or invalid session also clears locally without disclosure. |
| POST `/api/auth/logout-all` | Valid session, CSRF proof, `current_password` | 204, revoke all sessions and clear cookie |
| POST `/api/auth/password/change` | Valid session, CSRF proof, `current_password` and `new_password` | 204, invalidate all sessions and codes, clear cookie and require login |
| POST `/api/auth/activate` | `code` and `new_password`, pre-authentication protections | 204, consume activation grant and require login |
| POST `/api/auth/password/reset` | `code` and `new_password`, pre-authentication protections | 204, consume ordinary or suspended reset grant, invalidate prior access and preserve suspension if present |

Each hotel entry contains only its ID, display name, current role code and applicable department ID and name. An empty array is valid. These fields support navigation only. No raw session secret in JSON, credential metadata, audit history or unrelated memberships. The CSRF token is a separate proof and cannot authenticate a user. No separate CSRF endpoint is needed with this representation.

Use 401 for missing or invalid authentication or failed password proof, 403 for CSRF or forbidden operations, 404 for concealed resources, 409 for authorized visible conflicts, 422 for sanitized invalid input including a generic invalid, expired or spent code, 429 for throttling and 503 for unavailable authentication storage. Give safe retry guidance. Never echo submitted values in validation errors. No fallback principal. On 401 clear protected state, and on a scope denial discard affected views and refresh choices. Do not replay failed mutations automatically.

**Boundary.** Keep bootstrap, global administration and code issuance in trusted tooling. No public sign-up, email recovery request, refresh, role-switch or hotel-switch endpoint. Device listing and targeted remote logout are deferred. Milestone 5 owns business routes for memberships, catalogs, intake, complaints, approvals, discussion, inbox, analysis and reports. Reuse these authentication dependencies and enforce authorization independently on every route, including nested reads, exports and retries.

### Activation and reset requests

Send exactly `{"code":"<private code>","new_password":"<chosen password>"}` as JSON through either pre-authentication path above. Apply the same origin, Host, fetch metadata, content type, 16 KiB limit and custom header checks as login. Charge the shared peer budget before parsing and reserve a hashed purpose and code-digest key for canonical submissions. Invalid proof counts as a failure. Policy rejection after proof clears the key. Cancellation and outages release reservations. No cookie or session CSRF proof is needed or used. Neither path reads, sets nor clears a cookie. An unrelated signed-in browser stays signed in. After resetting the current account, a retained cookie references a revoked session and me returns 401. Clear protected views and log in afresh.

Success returns empty 204. Invalid codes of any kind and password policy failures return 422 with `{"detail":"Invalid input"}`. Admission failures use 403, throttling uses 429 with Retry-After and operational failure uses 503. Do not replay an uncertain mutation.

### Implemented request examples

Use the configured browser origin. These synthetic examples show JSON bodies in order for login, logout, logout-all and password change. Send `Content-Type: application/json`, `Origin: http://localhost:5173` (loopback example) and `X-HotelScope-Request: 1`. Both logout operations on live sessions and password change also need `X-CSRF-Token` from login or me. Let the browser manage the HttpOnly cookie. GET me takes no body.

```json
{"email":"desk@example.invalid","password":"<synthetic password>"}
```
```json
{}
```
```json
{"current_password":"<synthetic password>"}
```
```json
{"current_password":"<synthetic password>","new_password":"<different synthetic password>"}
```

The [HTTP adapter](../backend/app/authentication/http.py) streams at most 16 KiB of UTF-8 JSON per POST. Duplicate keys, extra fields, non-string inputs, invalid email syntax, unsupported media, query strings and malformed bodies receive 422. Wrong password proofs and malformed previous login cookies receive 401. Use a protected logout to clear an invalid cookie. Missing or untrusted mutation origins, missing or empty custom request headers and invalid CSRF proofs receive 403. GET permits absent Origin for same-origin reads. Every request must match the configured public scheme and Host. Unexpected Origin or cross-site or same-site sibling fetch metadata also fails on reads. Errors contain only a generic `detail` string. Callers should clear sensitive views even if logout returns 503. A failed commit cannot confirm revocation.

Both 200 responses use exactly this shape. Department fields are null for hotel managers. Hotels are sorted by name then UUID.

```json
{
  "user_id": "00000000-0000-4000-8000-000000000001",
  "display_name": "Synthetic Employee",
  "hotels": [{
    "hotel_id": "00000000-0000-4000-8000-000000000002",
    "display_name": "Synthetic Hotel",
    "role_code": "STAFF",
    "department_id": "00000000-0000-4000-8000-000000000003",
    "department_name": "Front Office"
  }],
  "csrf_token": "<session proof>"
}
```

After confirmed issuance or passive lookup, the [navigation query](../backend/app/authentication/navigation.py) checks the server-bound pair through the existing business boolean and returns only current eligible choices on the restricted application connection. No credential, activation column or session table grant is needed. No passive activity update occurs. Projection failure after commit can leave an undelivered session. Never automatically replay login. The one-time transport interface is consumed only after projection. The [browser adapter](../backend/app/authentication/browser.py) computes HMAC-SHA256 over a fixed versioned purpose string keyed by the random session bearer. The hex proof is separate from both bearer and stored digest. It survives restart, rotates on replacement and is checked in constant time. No additional signing key, client storage or database column is required.

### Deployment and limits

- Set `AUTH_ORIGIN` to one exact canonical public origin without trailing slash, credentials, query or path. Include any non-default port. Explicit HTTP port 80 and HTTPS port 443 are rejected at startup because canonical browser origins omit them. An empty origin with the default `AUTH_PROFILE=production` leaves authentication unavailable (503) and health independent. Production requires HTTPS at the application and a matching Host. The bundled HTTP server is for development. Do not enable untrusted proxy headers. Use protected TLS keys and database credentials managed outside Git and frontend builds. Review TLS termination and trusted peer configuration before deployment.
- Only for private loopback development, explicitly use `AUTH_PROFILE=loopback` and `AUTH_ORIGIN=http://localhost:5173` or the matching loopback IP and port. Keep both published ports bound to loopback. Never tunnel or share this profile. The Vite proxy preserves public Host and strips /api. CORS is disabled. Uvicorn ignores forwarded headers and disables access logging. Keep request bodies, URLs, cookies, proofs, bind parameters, result tracing and exception locals out of all upstream logs too. Invalid profiles, unsafe origin combinations or invalid limits stop startup.
- [Throttling](../backend/app/authentication/throttle.py) uses a locked, single-process monotonic clock and reserves pending attempts before verification. Login keys use trimmed PostgreSQL lower-case identifiers even for unknown accounts. Confirmation keys use the live immutable user UUID across devices. Keys for both are hashed in memory. `AUTH_LIMIT_FAILURES=5` in `AUTH_LIMIT_WINDOW=900` seconds starts a cooldown of `AUTH_LIMIT_INITIAL=30` seconds. A further failed probe doubles the delay up to `AUTH_LIMIT_MAXIMUM=900`. A successful proof resets its bucket, including when the proposed password fails policy. A quiet window expires failures. Operational failures and cancellation release reservations without recording a rejection.
- `AUTH_LIMIT_REQUESTS=30` per rolling minute covers login and live password confirmations together per direct peer, including requests that encounter operational failures. Vite users share the proxy address. `AUTH_LIMIT_KEYS=4096` caps each of the address and account maps. Traffic sweeps expired entries at most once per second. Full maps refuse new keys without evicting live limits. 429 includes integer `Retry-After` seconds. No persistent lockout. Restart clears counters. Require shared enforcement and a reviewed trusted proxy boundary before adding workers or replicas.
- After trusted browser admission, login consumes one peer slot before body parsing. Logout-all and password change validate the confirmation body and a single well-formed bearer first. Each atomically charges one slot before session lookup. A full peer budget returns 429 before database access. A conclusively invalid session or rejected CSRF proof refunds that lookup slot. After a live session and proof pass, the same charge covers account throttling, password verification and commit. Incorrect passwords, operational failures (including lookup outages) and cancellations retain the original peer charge until its rolling minute expires. No separate pending peer counter survives the request. Account reservations begin only after session and CSRF validation for confirmation, or identifier normalization for login. Only an invalid credential outcome inside that reservation counts as a rejection.
- Milestone 4.5B implements business rechecks after waits, on retries and inside report snapshots. Password replacement uses the authentication transaction above. Milestone 4.6A implements operator issuance and employee redemption. Milestone 4.6B adds internal administration. React password management, code redemption and all-device logout remain planned.

### Browser security and privacy

- Use a host-only HttpOnly, SameSite=Lax cookie with Path=/ and no Domain, Max-Age or Expires on issue. Production requires HTTPS, Secure and the `__Host-hotelscope_session` name. Clear at the same scope. An explicit loopback-only development profile may use `hotelscope_session` over HTTP without Secure. Never permit that exception on a shared network. See [cookie attributes](https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Set-Cookie).
- Default CORS to no cross-origin access. Configure the exact public browser origin including port. Reject missing, null or unexpected Origin on mutations. Require JSON and a custom `X-HotelScope-Request` header on every POST, including login and code redemption. For authenticated changes also validate `X-CSRF-Token` bound to the current session. Return it only to same-origin callers, keep it in memory and rotate with the session. Reject simple form submissions. No credentialed wildcard or arbitrary origin reflection. Apply the same checks to future business writes. See [OWASP CSRF guidance](https://cheatsheetseries.owasp.org/cheatsheets/Cross-Site_Request_Forgery_Prevention_Cheat_Sheet.html).
- HttpOnly does not stop scripts from acting as a user. Render guest, staff and AI text as untrusted data, avoid raw HTML and enforce a restrictive production Content Security Policy. No authentication secrets in web storage, analytics, model inputs, logs, request tracing or error details. Clear cached views on logout, identity change and hotel switch.
- Treat shared workstations, stolen cookies, enumeration, token replay, stale authority, cross-hotel disclosure and operator misuse as explicit threats. Test denials as well as successful flows. Before real deployment review MFA, HTTPS and proxy trust, distributed throttling, operator verification, secrets, incident response, backups, monitoring and capacity. Require approved retention, erasure and backup handling under [D-69](BUSINESS_LOGIC.md#decision-register) and AUTH-D16.

## Delivery and acceptance

These are delivery gates. A slice is complete only with its own passing checks and retained earlier regressions. The [3.9D demonstration](DEMO.md) uses synthetic identities and does not exercise these gates.

| Slice | Depends on | Measurable exit criteria |
| --- | --- | --- |
| 4.2 Persistence and privileges | Approved 4.1 design | Fresh and populated paths converge to the same catalog. Verify counts, checks, indexes, ACLs and functions independently. Legacy rows unchanged with null activation. Inject failure, retry, refuse populated downgrade and round-trip seed-only. |
| 4.3 Credentials | 4.2 | Verify normalized lookup, lengths 14/15/128/129, Unicode, blocklist, malformed verifier failure, rehash and equivalent denial responses. Measure bounded hash concurrency on supported container architectures. |
| 4.4 Sessions | 4.2–4.3 | Validate restart persistence, exact idle and absolute boundaries, five-session cap under concurrent issuance, one-device and all-device logout, stale verification denial and revocation races. |
| 4.5 FastAPI integration | 4.4 | Exercise login, me, logout, logout-all and change through HTTP. Assert cookies, origins, CSRF, throttle and redaction. Use the authenticated adapter against existing scoped services without publishing business routes. |
| 4.6A Global accounts | 4.2–4.5 | Trusted creation and issuance, private delivery, activation and reset HTTP contracts. Exactly one competing redemption wins. |
| 4.6B Administration | 4.6A | Test bootstrap, privacy-preserving hotel enrollment, suspension, replacement, two concurrent final-manager removals and emergency recovery with inconsistent evidence. |
| 4.7 React integration | 4.5–4.6 | Verify login, refresh, zero/one/multiple hotels, code redemption, password change, both logout paths, expiration and cache isolation across two browser profiles. |
| 4.8 Security verification | 4.2–4.7 | Run all permanent regressions on isolated storage, including blocked transactions, injected commit and audit failures, restored credentials, forged inputs and negative privilege probes. Record remaining external API gaps. |
| 4.9 Demonstration and handoff | 4.8 | Repeat setup twice without duplicates or password resets. Verify four roles, one shared user across two hotels, independent review, emergency revocation and session persistence. Document reproducible Windows and macOS runs and actual evidence separately from planned tests. |

### Permanent regressions

Retain the [existing backend, migration and frontend inventory](ACCEPTANCE_TESTS.md#inventory-and-future-work) and [isolated test protections](INTEGRITY_TESTS.md#execution-and-isolation). Keep historical migration projects pinned to their intended revisions. Add successor-specific tests alongside them. Keep all groups below as release requirements after their owning slice.

| Group | Required evidence |
| --- | --- |
| AUTH-R01 Database | Fresh, populated, drift, offline SQL, fail/retry and both downgrade cases. Compare every legacy ID, timestamp, hash and reservation without logging secrets. Test missing PUBLIC schema USAGE, excess grants, function defaults, unsafe owners and wrong provisioning order. Deny credential access via SQL, ORM, relationships and business functions. |
| AUTH-R02 Authentication | Unknown, suspended, deleted, unactivated and legacy identities fail uniformly. Test rate limits, oversized input, password policy, rehash, log redaction, database outage, no cookie on failed commit and no accidental activation from reset. |
| AUTH-R03 Concurrency | Use independent committed connections, controlled clocks and observed waits. Race login against reset and suspension, touch against logout, competing sixth logins, two redemptions, replacement against revocation and manager removal against enrollment. Include expiry equality, rollback and stale retries. |
| AUTH-R04 Authorization | Preserve S1, S2, S5 and V13-07 boundaries where implemented, V13-10/11 independence and freeze behavior, journeys H and I, snapshot reports, scoped receipts and inbox isolation. Test forged actor fields, disabled departments, zero memberships, planned last-manager denial and emergency removal without fallback. Keep wider HTTP coverage pending Milestone 5. |
| AUTH-R05 Browser and recovery | Exercise the actual proxy, cookie scope, CSRF including login, CORS denial, cache clearing, restart, lost-response behavior and post-restore invalidation. Verify no secret in JSON errors, storage, logs or URLs. |

### Synthetic demonstration

Use a dedicated, explicitly marked disposable Compose project and volume separate from development and integrity projects. Verify server, database, project marker, role and revision before writes. Refuse an unmarked destination. Provide an opt-in container command usable in PowerShell and macOS shells without host Python or Node. Never seed accounts on startup or in migrations.

Reuse [synthetic hotel configuration](../backend/app/business/demo.py). Provision distinct `example.invalid` accounts for the hotel manager, Front Office receptionist and a department manager and staff member in each of Housekeeping and Maintenance. Add a second hotel for the shared-user regression. Record actual synthetic activation at direct setup. Accept fresh passwords privately through hidden prompts, hash in the container and never publish defaults, pass secrets on command lines or print them. Reruns preserve IDs, credentials, suspensions and retirements. No real guests, production secrets, email or live model dependency.

## Remaining checks after 4.4B

The approved choices settle the account and session model. The following engineering risks remain open for verification. They do not authorize any change to historical contracts.

- **Privilege staging.** The baseline provisioner handles two logins. Authentication preparation adds two independent logins. Rehearse recovery and verify effective ACLs on each target PostgreSQL build before rollout. ORM parity grants no direct runtime access to authentication tables.
- **Legacy access.** The session check requires activation. Only historical isolated tests bypass the session check. Count only usable managers for planned removals, check retained memberships before activation and rehearse recovery for a hotel with no eligible manager.
- **Revocation races.** Keep the [transactional observations](#business-transaction-authorization) and [concurrency regressions](INTEGRITY_TESTS.md#authenticated-business-checks) when adding business HTTP routes. Never use independent commits for one required security change.
- **Operational trust.** Finalize operator identity verification, private code delivery, rate-limit capacity and environment guard tests before onboarding. Production deployment remains unapproved.
