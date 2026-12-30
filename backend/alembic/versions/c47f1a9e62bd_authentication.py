"""Authentication persistence. Run prepare and release separately under writer exclusion."""

from alembic import op


revision = "c47f1a9e62bd"
down_revision = "b83c29e41f06"
branch_labels = None
depends_on = None

BASE = (
    "alembic_version", "users", "hotels", "roles", "review_sources", "departments",
    "hotel_memberships", "complaint_categories", "sla_policies", "reviews", "analysis_runs",
    "analysis_steps", "complaints", "complaint_history", "complaint_assignment_history",
    "complaint_comments", "analysis_issues", "ai_feedback", "complaint_mentions", "notifications",
)
AUTH = ("auth_sessions", "auth_tokens", "auth_events")

TABLES = """
ALTER TABLE public.users ADD COLUMN activated_at timestamptz,
    ADD CONSTRAINT ck_users_activation CHECK (
        activated_at IS NULL OR (isfinite(activated_at) AND activated_at >= created_at)
    );

CREATE TABLE public.auth_sessions (
    id uuid CONSTRAINT pk_auth_sessions PRIMARY KEY,
    user_id uuid NOT NULL CONSTRAINT fk_auth_sessions_user_id REFERENCES public.users(id) ON DELETE RESTRICT,
    token_digest bytea NOT NULL CONSTRAINT uq_auth_sessions_token_digest UNIQUE,
    created_at timestamptz NOT NULL,
    last_seen_at timestamptz NOT NULL,
    idle_expires_at timestamptz NOT NULL,
    absolute_expires_at timestamptz NOT NULL,
    revoked_at timestamptz,
    revocation_reason varchar(24),
    CONSTRAINT ck_auth_sessions_digest CHECK (octet_length(token_digest) = 32),
    CONSTRAINT ck_auth_sessions_lifetime CHECK (
        isfinite(created_at) AND isfinite(absolute_expires_at)
        AND created_at <= last_seen_at AND last_seen_at < idle_expires_at
        AND idle_expires_at <= absolute_expires_at
        AND idle_expires_at <= last_seen_at + interval '30 minutes'
        AND absolute_expires_at = created_at + interval '8 hours'
    ),
    CONSTRAINT ck_auth_sessions_revocation CHECK (
        (revoked_at IS NULL AND revocation_reason IS NULL)
        OR (revoked_at IS NOT NULL AND isfinite(revoked_at) AND revoked_at >= last_seen_at
            AND revocation_reason IS NOT NULL AND revocation_reason IN
            ('LOGOUT','LOGOUT_ALL','REPLACEMENT','CAPACITY','PASSWORD_CHANGE','PASSWORD_RESET',
             'SUSPENSION','EMERGENCY','RESTORE'))
    )
);
CREATE INDEX ix_auth_sessions_user ON public.auth_sessions(user_id, created_at, id) WHERE revoked_at IS NULL;
CREATE INDEX ix_auth_sessions_expiry ON public.auth_sessions(idle_expires_at);

CREATE TABLE public.auth_tokens (
    id uuid CONSTRAINT pk_auth_tokens PRIMARY KEY,
    user_id uuid NOT NULL CONSTRAINT fk_auth_tokens_user_id REFERENCES public.users(id) ON DELETE RESTRICT,
    purpose varchar(20) NOT NULL,
    token_digest bytea NOT NULL CONSTRAINT uq_auth_tokens_token_digest UNIQUE,
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL,
    used_at timestamptz,
    revoked_at timestamptz,
    CONSTRAINT ck_auth_tokens_digest CHECK (octet_length(token_digest) = 32),
    CONSTRAINT ck_auth_tokens_purpose CHECK (purpose IN ('ACTIVATION','PASSWORD_RESET')),
    CONSTRAINT ck_auth_tokens_expiry CHECK (isfinite(created_at) AND isfinite(expires_at) AND created_at < expires_at),
    CONSTRAINT ck_auth_tokens_terminal CHECK (
        num_nonnulls(used_at, revoked_at) <= 1
        AND (used_at IS NULL OR (used_at >= created_at AND used_at < expires_at))
        AND (revoked_at IS NULL OR (isfinite(revoked_at) AND revoked_at >= created_at))
    )
);
CREATE UNIQUE INDEX uq_auth_tokens_outstanding ON public.auth_tokens(user_id, purpose)
    WHERE used_at IS NULL AND revoked_at IS NULL;
CREATE INDEX ix_auth_tokens_expiry ON public.auth_tokens(expires_at);

CREATE TABLE public.auth_events (
    id uuid CONSTRAINT pk_auth_events PRIMARY KEY,
    occurred_at timestamptz NOT NULL,
    request_id uuid NOT NULL,
    event_type varchar(32) NOT NULL,
    outcome varchar(8) NOT NULL,
    reason_code varchar(32),
    subject_user_id uuid CONSTRAINT fk_auth_events_subject_user_id REFERENCES public.users(id) ON DELETE RESTRICT,
    actor_user_id uuid CONSTRAINT fk_auth_events_actor_user_id REFERENCES public.users(id) ON DELETE RESTRICT,
    operator_ref uuid,
    hotel_id uuid CONSTRAINT fk_auth_events_hotel_id REFERENCES public.hotels(id) ON DELETE RESTRICT,
    membership_id uuid,
    CONSTRAINT fk_auth_events_membership_id FOREIGN KEY (hotel_id, membership_id)
        REFERENCES public.hotel_memberships(hotel_id, id) ON DELETE RESTRICT,
    CONSTRAINT ck_auth_events_time CHECK (isfinite(occurred_at)),
    CONSTRAINT ck_auth_events_outcome CHECK (outcome IN ('SUCCESS','DENIAL','FAILURE')),
    CONSTRAINT ck_auth_events_reason CHECK (reason_code IN
        ('INVALID_PROOF','INELIGIBLE','LIMIT','EXPIRED','REPLAY','CONFLICT','UNAVAILABLE',
         'CAPACITY','COMPROMISE','PLANNED','EMERGENCY','RESTORE','REPLACEMENT')),
    CONSTRAINT ck_auth_events_scope CHECK (
        (event_type IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE',
                        'MEMBERSHIP_EMERGENCY','HOTEL_BOOTSTRAP','HOTEL_RECOVERY')
         AND hotel_id IS NOT NULL AND membership_id IS NOT NULL)
        OR (event_type NOT IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE',
                               'MEMBERSHIP_EMERGENCY','HOTEL_BOOTSTRAP','HOTEL_RECOVERY')
            AND hotel_id IS NULL AND membership_id IS NULL)
    ),
    CONSTRAINT ck_auth_events_attribution CHECK (
        CASE
            WHEN event_type IN ('LOGIN','THROTTLE','ACTIVATION','PASSWORD_RESET') THEN
                operator_ref IS NULL AND actor_user_id IS NULL
                AND (outcome <> 'SUCCESS' OR (subject_user_id IS NOT NULL AND event_type <> 'THROTTLE'))
            WHEN event_type IN ('LOGOUT','LOGOUT_ALL','PASSWORD_CHANGE','REHASH') THEN
                actor_user_id IS NOT NULL AND subject_user_id IS NOT NULL
                AND actor_user_id = subject_user_id AND operator_ref IS NULL
            WHEN event_type IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE','MEMBERSHIP_EMERGENCY') THEN
                actor_user_id IS NOT NULL AND subject_user_id IS NOT NULL AND operator_ref IS NULL
            WHEN event_type = 'SESSION_REVOKE' THEN
                subject_user_id IS NOT NULL AND num_nonnulls(operator_ref, actor_user_id) = 1
            WHEN event_type IN ('ACCOUNT_CREATE','ENROLLMENT','ACTIVATION_ISSUE','RESET_ISSUE',
                                'SUSPENSION','RESTORATION','HOTEL_BOOTSTRAP','HOTEL_RECOVERY') THEN
                operator_ref IS NOT NULL AND actor_user_id IS NULL AND subject_user_id IS NOT NULL
            ELSE false
        END
    )
);
CREATE INDEX ix_auth_events_subject ON public.auth_events(subject_user_id, occurred_at DESC);
CREATE INDEX ix_auth_events_time ON public.auth_events(occurred_at);
REVOKE ALL ON public.auth_sessions, public.auth_tokens, public.auth_events
    FROM PUBLIC, hotelscope_app, hotelscope_auth, hotelscope_operator;
"""

# Signature, permitted caller, DDL. No session issuance or reset API in 4.2A.
FUNCTIONS = {
    "auth_lookup(text)": ("hotelscope_auth", """
        CREATE FUNCTION public.auth_lookup(login_email text)
        RETURNS TABLE(user_id uuid, verifier text)
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $lookup$
            SELECT u.id, u.password_hash FROM public.users u
            WHERE lower(u.email) = lower(login_email) AND u.is_active
              AND u.deleted_at IS NULL AND u.activated_at IS NOT NULL
        $lookup$
    """),
    "auth_session_valid(uuid,uuid)": ("hotelscope_app", """
        CREATE FUNCTION public.auth_session_valid(session_ref uuid, subject uuid)
        RETURNS boolean LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $valid$
            SELECT EXISTS (
                SELECT FROM public.auth_sessions s JOIN public.users u ON u.id = s.user_id
                WHERE s.id = session_ref AND s.user_id = subject AND s.revoked_at IS NULL
                  AND u.is_active AND u.deleted_at IS NULL AND u.activated_at IS NOT NULL
                  AND clock_timestamp() >= s.last_seen_at AND clock_timestamp() < s.idle_expires_at
                  AND clock_timestamp() < s.absolute_expires_at
            )
        $valid$
    """),
    "auth_rehash(uuid,text,text,uuid)": ("hotelscope_auth", r"""
        CREATE FUNCTION public.auth_rehash(subject uuid, expected text, replacement text, request_ref uuid)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $rehash$
        DECLARE stamp timestamptz;
        BEGIN
            IF replacement = expected OR octet_length(replacement) > 512
               OR replacement !~ '^[$]argon2id[$]v=19[$]m=[1-9][0-9]*,t=[1-9][0-9]*,p=[1-9][0-9]*[$][A-Za-z0-9+/]{22,}[$][A-Za-z0-9+/]{43,}$'
            THEN RETURN false; END IF;
            PERFORM FROM public.users u WHERE u.id = subject AND u.is_active
                AND u.deleted_at IS NULL AND u.activated_at IS NOT NULL AND u.password_hash = expected
                FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            stamp := clock_timestamp();
            UPDATE public.users SET password_hash = replacement,
                updated_at = greatest(created_at, updated_at, stamp) WHERE id = subject;
            INSERT INTO public.auth_events
                (id, occurred_at, request_id, event_type, outcome, subject_user_id, actor_user_id)
                VALUES (gen_random_uuid(), stamp, request_ref, 'REHASH', 'SUCCESS', subject, subject);
            RETURN true;
        END
        $rehash$
    """),
    "auth_create_pending(uuid,text,text,text,text,uuid,uuid)": ("hotelscope_operator", """
        CREATE FUNCTION public.auth_create_pending(subject uuid, given_name text, family_name text,
                                                   address text, unusable_hash text, operator_id uuid, request_ref uuid)
        RETURNS uuid LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $pending$
        DECLARE stamp timestamptz := clock_timestamp();
        BEGIN
            -- Caller must discard the random input before storing its verifier.
            IF octet_length(unusable_hash) > 512
               OR unusable_hash !~ '^[$]argon2id[$]v=19[$]m=[1-9][0-9]*,t=[1-9][0-9]*,p=[1-9][0-9]*[$][A-Za-z0-9+/]{22,}[$][A-Za-z0-9+/]{43,}$'
            THEN RETURN NULL; END IF;
            INSERT INTO public.users
                (id, first_name, last_name, email, password_hash, is_active, created_at, updated_at)
                VALUES (subject, given_name, family_name, address, unusable_hash, false, stamp, stamp);
            INSERT INTO public.auth_events
                (id, occurred_at, request_id, event_type, outcome, subject_user_id, operator_ref)
                VALUES (gen_random_uuid(), stamp, request_ref, 'ACCOUNT_CREATE', 'SUCCESS', subject, operator_id);
            RETURN subject;
        END
        $pending$
    """),
}

# Transition checks are independent of caller privileges. These invoker triggers
# never read credential data or grant anyone write access.
TRANSITIONS = """
CREATE FUNCTION public.auth_guard_transition() RETURNS trigger
LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp
AS $guard$
BEGIN
    IF TG_TABLE_NAME = 'users' THEN
        IF OLD.activated_at IS NOT NULL AND OLD.activated_at IS DISTINCT FROM NEW.activated_at THEN
            RAISE EXCEPTION 'Activation is immutable' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'auth_events' THEN
        RAISE EXCEPTION 'Security events are append-only' USING ERRCODE = '23514';
    ELSIF TG_TABLE_NAME = 'auth_tokens' THEN
        IF OLD.used_at IS NOT NULL OR OLD.revoked_at IS NOT NULL
           OR (OLD.id, OLD.user_id, OLD.purpose, OLD.token_digest, OLD.created_at, OLD.expires_at)
              IS DISTINCT FROM
              (NEW.id, NEW.user_id, NEW.purpose, NEW.token_digest, NEW.created_at, NEW.expires_at) THEN
            RAISE EXCEPTION 'Invalid token transition' USING ERRCODE = '23514';
        END IF;
    ELSIF TG_TABLE_NAME = 'auth_sessions' THEN
        IF OLD.revoked_at IS NOT NULL OR NEW.last_seen_at < OLD.last_seen_at
           OR NEW.last_seen_at >= OLD.idle_expires_at
           OR (OLD.id, OLD.user_id, OLD.token_digest, OLD.created_at, OLD.absolute_expires_at)
              IS DISTINCT FROM
              (NEW.id, NEW.user_id, NEW.token_digest, NEW.created_at, NEW.absolute_expires_at) THEN
            RAISE EXCEPTION 'Invalid session transition' USING ERRCODE = '23514';
        END IF;
    END IF;
    RETURN NEW;
END
$guard$;
REVOKE ALL ON FUNCTION public.auth_guard_transition() FROM PUBLIC;
CREATE TRIGGER guard_activation BEFORE UPDATE OF activated_at ON public.users
    FOR EACH ROW EXECUTE FUNCTION public.auth_guard_transition();
CREATE TRIGGER guard_token BEFORE UPDATE ON public.auth_tokens
    FOR EACH ROW EXECUTE FUNCTION public.auth_guard_transition();
CREATE TRIGGER guard_session BEFORE UPDATE ON public.auth_sessions
    FOR EACH ROW EXECUTE FUNCTION public.auth_guard_transition();
CREATE TRIGGER guard_event BEFORE UPDATE OR DELETE OR TRUNCATE ON public.auth_events
    FOR EACH STATEMENT EXECUTE FUNCTION public.auth_guard_transition();
"""

# Normalized PostgreSQL 17 catalog signatures from the isolated installation.
# Includes direct table and column ACLs, triggers, function bodies and owners.
# Function and schema ACLs change at release and are verified separately.
CATALOG = """
WITH objects AS (
    SELECT c.relname::text name, jsonb_build_array(
        c.relkind, c.relowner::regrole::text,
        CASE WHEN c.relkind = 'r' AND c.relname IN ('users','auth_sessions','auth_tokens','auth_events')
             THEN coalesce(c.relacl, acldefault('r', c.relowner))::text
             ELSE c.relacl::text END,
        c.relpersistence, c.relrowsecurity,
        c.relforcerowsecurity, c.relispartition, c.reloptions, c.relreplident,
        (SELECT jsonb_agg(jsonb_build_array(
            a.attname, format_type(a.atttypid, a.atttypmod), a.attnotnull, a.attgenerated,
            a.attidentity, a.attcollation::regcollation::text, a.attacl::text,
            pg_get_expr(d.adbin, d.adrelid)) ORDER BY a.attnum)
         FROM pg_attribute a LEFT JOIN pg_attrdef d
         ON d.adrelid = a.attrelid AND d.adnum = a.attnum
         WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped),
        (SELECT jsonb_agg(jsonb_build_array(k.conname, k.convalidated, pg_get_constraintdef(k.oid))
                          ORDER BY k.conname COLLATE "C") FROM pg_constraint k WHERE k.conrelid = c.oid),
        (SELECT jsonb_agg(jsonb_build_array(i.indisvalid, i.indisready, i.indislive,
            pg_get_indexdef(i.indexrelid)) ORDER BY idx.relname COLLATE "C")
         FROM pg_index i JOIN pg_class idx ON idx.oid = i.indexrelid WHERE i.indrelid = c.oid),
        (SELECT jsonb_agg(jsonb_build_array(t.tgenabled, pg_get_triggerdef(t.oid))
                          ORDER BY t.tgname COLLATE "C")
         FROM pg_trigger t WHERE t.tgrelid = c.oid AND NOT t.tgisinternal)
    ) AS definition
    FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind NOT IN ('i','I')
    UNION ALL
    SELECT t.typname, jsonb_build_array(t.typowner::regrole::text, t.typacl::text,
        (SELECT jsonb_agg(enumlabel ORDER BY enumsortorder) FROM pg_enum WHERE enumtypid = t.oid))
    FROM pg_type t WHERE t.typnamespace = 'public'::regnamespace AND t.typtype = 'e'
    UNION ALL
    SELECT p.proname, jsonb_build_array(p.proowner::regrole::text, pg_get_functiondef(p.oid))
    FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace
)
SELECT encode(sha256(convert_to(jsonb_agg(jsonb_build_array(name, definition)
    ORDER BY name COLLATE "C")::text, 'UTF8')), 'hex') FROM objects
"""
# Frozen from clean migrations on PG 17.12, never learned from the target.
# Reparse pg_get_constraintdef and pg_get_indexdef on pristine objects to
# reproduce pg_dump's array casts and AND grouping. Keep entire catalogs
# together: original, reparsed parent, and (only at head) fully reparsed.
SIGNATURES = {
    False: (
        "f1996f68918ede76a3e86d285ad97046938f67f462f87d1bf0e45051d0917543",
        "7a5434528817701d5f72d6011773e0cee1130fb2ff788f6b9daebcc2941879e4",
    ),
    True: (
        "f4962383abbc09402e53d71cc9852c96c63b2abaa80802d774757f9e8163a56b",
        "269d5ba4170606376a20951108737b430a94c6c89a2484341483e76001566475",
        "62d2d386473c0a0eba0a106fb6a35ff1a8d9db816956e8a8f85d7be9ec69a272",
    ),
}

SETTINGS = """
SET LOCAL search_path = public, pg_temp;
SET LOCAL intervalstyle = postgres;
SET LOCAL quote_all_identifiers = off;
SET LOCAL standard_conforming_strings = on;
"""


def guard(target, released=False):
    """Run as migrator, also from the separate schema-owner release transaction."""
    accepted = ", ".join(f"'{digest}'" for digest in SIGNATURES[target])
    grants = ", ".join(
        f"('public.{signature}'::regprocedure::oid, '{role}'::regrole::oid)"
        for signature, (role, _) in FUNCTIONS.items()
    ) if target and released else "(NULL::oid, NULL::oid)"
    return f"""
    DO $check$
    DECLARE
        r record;
        a oid := 'hotelscope_app'::regrole;
        m oid := 'hotelscope_migrator'::regrole;
        h oid := 'hotelscope_auth'::regrole;
        o oid := 'hotelscope_operator'::regrole;
        ns oid := 'public'::regnamespace;
        live boolean := {released};
    BEGIN
        IF current_user <> 'hotelscope_migrator' OR current_schema() IS DISTINCT FROM 'public'
           OR current_setting('server_version_num')::int / 10000 <> 17 THEN
            RAISE EXCEPTION 'Wrong migration context';
        END IF;
        FOR r IN SELECT * FROM pg_roles WHERE oid IN (a,m,h,o) LOOP
            IF r.rolsuper OR r.rolcreatedb OR r.rolcreaterole OR r.rolreplication OR r.rolbypassrls
               OR NOT r.rolcanlogin OR EXISTS (
                   SELECT FROM pg_auth_members WHERE r.oid IN (roleid, member))
               OR NOT has_database_privilege(r.oid, current_database(), 'CONNECT')
               OR has_database_privilege(r.oid, current_database(), 'CREATE')
               OR has_database_privilege(r.oid, current_database(), 'TEMP')
               OR has_database_privilege(r.oid, current_database(), 'CONNECT WITH GRANT OPTION')
               OR has_schema_privilege(r.oid, ns, 'CREATE') <> (r.oid = m)
               OR ((r.oid IN (a,m) OR live) AND NOT has_schema_privilege(r.oid, ns, 'USAGE'))
            THEN RAISE EXCEPTION 'Unsafe role or database privileges'; END IF;
        END LOOP;
        -- CONNECT inherited from PUBLIC must not mask missing direct grants.
        IF (SELECT count(*) FROM pg_database db, aclexplode(db.datacl) g
            WHERE db.datname = current_database() AND g.grantee IN (a,m,h,o)
              AND g.grantor = db.datdba AND g.privilege_type = 'CONNECT'
              AND NOT g.is_grantable) <> 4 THEN
            RAISE EXCEPTION 'Unexpected database ACL';
        END IF;
        IF EXISTS (
            SELECT FROM pg_namespace n, aclexplode(n.nspacl) g WHERE n.oid = ns AND (
                g.is_grantable OR g.grantor <> n.nspowner OR NOT (
                    g.grantee IN (m,n.nspowner)
                    OR (g.privilege_type = 'USAGE' AND (g.grantee IN (0,a) OR (live AND g.grantee IN (h,o))))
                ))
        ) OR (SELECT count(*) FROM pg_namespace n, aclexplode(n.nspacl) g
              WHERE n.oid = ns AND g.grantee IN (a,m,h,o) AND g.privilege_type = 'USAGE')
              <> (CASE WHEN live THEN 4 ELSE 2 END)
          OR (SELECT nspowner FROM pg_namespace WHERE oid = ns) NOT IN
              ('pg_database_owner'::regrole, (SELECT datdba FROM pg_database WHERE datname = current_database()))
          OR EXISTS (SELECT FROM pg_default_acl WHERE defaclrole IN (m,a,h,o)
                     AND defaclnamespace IN (0,ns) AND defaclobjtype IN ('r','T','f','S'))
        THEN RAISE EXCEPTION 'Unexpected schema or default ACL'; END IF;
        IF (({CATALOG}) IN ({accepted})) IS NOT TRUE
           OR EXISTS (SELECT FROM pg_inherits i JOIN pg_class c ON c.oid IN (i.inhrelid,i.inhparent)
                      WHERE c.relnamespace = ns)
           OR EXISTS (SELECT FROM pg_rewrite w JOIN pg_class c ON w.ev_class = c.oid WHERE c.relnamespace = ns)
           OR EXISTS (SELECT FROM pg_constraint k WHERE k.connamespace = ns AND k.contype = 'f'
                      AND (SELECT count(*) FROM pg_trigger t WHERE t.tgconstraint = k.oid
                           AND t.tgisinternal AND t.tgenabled IN ('O','A')) <> 4)
        THEN RAISE EXCEPTION 'Unexpected catalog, owner or object grants'; END IF;
        IF EXISTS (
            WITH expected AS (SELECT * FROM (VALUES {grants}) v(fn, caller) WHERE fn IS NOT NULL),
            actual AS (
                SELECT p.oid fn, g.grantee caller, g.grantor, g.is_grantable, g.privilege_type
                FROM pg_proc p, aclexplode(coalesce(p.proacl, acldefault('f',p.proowner))) g
                WHERE p.pronamespace = ns
            )
            SELECT FROM actual x FULL JOIN (
                SELECT * FROM expected UNION ALL SELECT oid, m FROM pg_proc WHERE pronamespace = ns
            ) e USING (fn,caller)
            WHERE x.fn IS NULL OR e.fn IS NULL OR x.grantor <> m OR x.is_grantable
               OR x.privilege_type <> 'EXECUTE'
               OR NOT has_function_privilege(e.caller,e.fn,'EXECUTE')
        ) THEN RAISE EXCEPTION 'Unexpected function ACL'; END IF;
        IF EXISTS (
            SELECT FROM pg_depend d JOIN pg_proc p ON d.refobjid = p.oid
            WHERE d.refclassid = 'pg_proc'::regclass AND p.pronamespace = ns
              AND NOT (d.classid = 'pg_trigger'::regclass AND EXISTS (
                  SELECT FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid
                  WHERE t.oid = d.objid AND c.relnamespace = ns))
        ) OR EXISTS (
            SELECT FROM pg_depend d JOIN pg_type t ON d.refobjid IN (t.oid, t.typarray)
            JOIN pg_class c ON c.oid = t.typrelid
            WHERE d.refclassid = 'pg_type'::regclass AND c.relnamespace = ns AND d.deptype <> 'i'
        ) OR EXISTS (
            SELECT FROM pg_depend d JOIN pg_class c ON c.oid = d.refobjid
            WHERE d.refclassid = 'pg_class'::regclass AND c.relnamespace = ns AND c.relkind = 'r'
              AND d.deptype <> 'i' AND NOT (
                (d.classid = 'pg_class'::regclass AND EXISTS (
                    SELECT FROM pg_class WHERE oid=d.objid AND relnamespace=ns))
                OR (d.classid = 'pg_constraint'::regclass AND EXISTS (
                    SELECT FROM pg_constraint WHERE oid=d.objid AND connamespace=ns))
                OR d.classid IN ('pg_attrdef'::regclass,'pg_trigger'::regclass))
        ) THEN RAISE EXCEPTION 'Unexpected dependencies'; END IF;
    END;
    $check$
    """


def lock_sql(target):
    tables = BASE + (AUTH if target else ())
    return "LOCK TABLE " + ", ".join("public." + t for t in tables) + " IN ACCESS EXCLUSIVE MODE"


def check_revision(expected):
    return f"""
    DO $version$
    BEGIN
        IF (SELECT array_agg(version_num::text) FROM public.alembic_version)
            IS DISTINCT FROM ARRAY['{expected}'] THEN
            RAISE EXCEPTION 'Unexpected revision';
        END IF;
    END;
    $version$
    """


def seed_only():
    for table in BASE + AUTH:
        if table not in ("alembic_version", "roles", "review_sources"):
            yield f"""
            DO $empty$
            BEGIN
                IF EXISTS (SELECT FROM public.{table}) THEN
                    RAISE EXCEPTION 'Refusing populated downgrade: {table} contains data';
                END IF;
            END;
            $empty$
            """
    yield """
        DO $seeds$
        BEGIN
            IF (SELECT count(*) FROM roles) <> 4
               OR EXISTS (
                   SELECT FROM roles WHERE description IS NOT NULL OR (id, code, name) NOT IN (
                       ('eececb4f-1994-401e-83ea-81d0fc6ff531', 'HOTEL_MANAGER', 'Hotel Manager'),
                       ('9d2c0784-eeff-4bb4-92e6-52456c7921d6', 'DEPARTMENT_MANAGER', 'Department Manager'),
                       ('e9016493-917a-494c-8237-e30ec09e9810', 'STAFF', 'Staff'),
                       ('f0f273bc-e8e7-4fd2-9260-4acf1280ffe7', 'RECEPTIONIST', 'Receptionist')
                   )
               ) OR (SELECT count(*) FROM review_sources) <> 7
               OR EXISTS (
                   SELECT FROM review_sources WHERE NOT is_active OR created_at <> updated_at
                     OR (id, code, name) NOT IN (
                       ('3b491770-76b6-4480-a2ce-d89d55df4607', 'GOOGLE', 'Google'),
                       ('118fcfd8-df91-4ecb-bc72-a8be5ddb3048', 'BOOKING', 'Booking.com'),
                       ('59fe84b2-7abd-4df1-a866-2712b414fd93', 'TRIPADVISOR', 'Tripadvisor'),
                       ('7ea6214c-6c20-4b53-9768-5c4081a3e88a', 'EXPEDIA', 'Expedia'),
                       ('ef259466-7dd6-42ec-ad5d-c314f918406a', 'EMAIL', 'Email'),
                       ('84f37224-5e63-446e-9353-81abe1051013', 'IN_PERSON', 'In Person'),
                       ('0db7f56e-9def-4a1d-9123-e3c3216cacfa', 'OTHER', 'Other')
                   )
               ) OR (SELECT count(DISTINCT created_at) FROM roles) <> 1
                 OR (SELECT count(DISTINCT created_at) FROM review_sources) <> 1
                 -- v1.2 uses transaction start (now()) for roles, followed by
                 -- one clock_timestamp() for sources. Equality is legitimate.
                 -- This bounds the instants, it cannot prove their original values.
                 OR (SELECT min(created_at) FROM roles) > (SELECT min(created_at) FROM review_sources)
                 OR EXISTS (SELECT FROM roles WHERE NOT isfinite(created_at))
                 OR EXISTS (SELECT FROM review_sources WHERE NOT isfinite(created_at))
            THEN
                RAISE EXCEPTION 'Refusing downgrade with modified lookup seeds';
            END IF;
        END;
        $seeds$
    """


def upgrade():
    op.execute(SETTINGS)
    op.execute(lock_sql(False))
    op.execute(check_revision(down_revision))
    op.execute(guard(False))
    op.execute(TABLES)
    op.execute(TRANSITIONS)
    for signature, (_, definition) in FUNCTIONS.items():
        op.execute(definition)
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
    op.execute("""
        DO $legacy$
        BEGIN
            IF EXISTS (SELECT FROM public.users WHERE activated_at IS NOT NULL) THEN
                RAISE EXCEPTION 'Unexpected legacy activation';
            END IF;
        END;
        $legacy$
    """)
    op.execute(guard(True))


def downgrade():
    op.execute(SETTINGS)
    op.execute(lock_sql(True))
    op.execute(check_revision(revision))
    op.execute(guard(True))
    for check in seed_only():
        op.execute(check)
    for signature in FUNCTIONS:
        op.execute(f"DROP FUNCTION public.{signature} RESTRICT")
    op.execute("""
        DROP TRIGGER guard_activation ON public.users;
        DROP TABLE public.auth_events RESTRICT;
        DROP TABLE public.auth_tokens RESTRICT;
        DROP TABLE public.auth_sessions RESTRICT;
        DROP FUNCTION public.auth_guard_transition() RESTRICT;
        ALTER TABLE public.users DROP CONSTRAINT ck_users_activation, DROP COLUMN activated_at RESTRICT;
    """)
    op.execute(guard(False))
