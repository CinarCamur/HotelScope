"""Hotel administration and operator revocation on the existing v1.4 tables."""

from pathlib import Path
from runpy import run_path

from alembic import op


revision = "ab62d509fc81"
down_revision = "f46a7c31b902"
branch_labels = None
depends_on = None

PARENT = Path(__file__).with_name("f46a7c31b902_account_codes.py")
parent = run_path(str(PARENT))
SETTINGS = parent["SETTINGS"]
lock_sql = parent["lock_sql"]
check_revision = parent["check_revision"]
seed_only = parent["seed_only"]
phase_guard = parent["phase_guard"]

# ENROLLMENT already requires operator attribution. Preserve the original
# unscoped shape, and permit a hotel referral or an approved retained job.
OLD_SCOPE = """
            (event_type IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE',
                            'MEMBERSHIP_EMERGENCY','HOTEL_BOOTSTRAP','HOTEL_RECOVERY')
             AND hotel_id IS NOT NULL AND membership_id IS NOT NULL)
            OR (event_type NOT IN ('MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE','MEMBERSHIP_REPLACE',
                                   'MEMBERSHIP_EMERGENCY','HOTEL_BOOTSTRAP','HOTEL_RECOVERY')
                AND hotel_id IS NULL AND membership_id IS NULL)
"""
SCOPE = OLD_SCOPE + """
            OR (event_type = 'ENROLLMENT' AND hotel_id IS NOT NULL AND (
                (membership_id IS NULL AND reason_code IS NULL)
                OR (membership_id IS NOT NULL AND reason_code IS NOT DISTINCT FROM 'RESTORE')
            ))
"""


def scope_sql(condition):
    # A reloaded authentication catalog has PostgreSQL's reparsed array
    # casts. Preserve that representation in both migration directions.
    return f"""
        ALTER TABLE public.auth_events DROP CONSTRAINT ck_auth_events_scope,
            ADD CONSTRAINT ck_auth_events_scope CHECK ({condition});
        DO $scope$
        BEGIN
            IF EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'public.auth_events'::regclass
                       AND conname = 'ck_auth_events_outcome'
                       AND strpos(pg_get_constraintdef(oid),'ANY (ARRAY[') > 0) THEN
                EXECUTE 'ALTER TABLE public.auth_events DROP CONSTRAINT ck_auth_events_scope, '
                    || 'ADD CONSTRAINT ck_auth_events_scope ' ||
                    (SELECT pg_get_constraintdef(oid) FROM pg_constraint
                     WHERE conrelid = 'public.auth_events'::regclass AND conname = 'ck_auth_events_scope');
            END IF;
        END
        $scope$
    """


PRIVATE = {
    "auth_unsettled(uuid)": """
        CREATE FUNCTION public.auth_unsettled(subject uuid)
        RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $work$
            SELECT EXISTS (
                SELECT FROM public.hotel_memberships m JOIN public.complaints c
                    ON c.hotel_id = m.hotel_id AND c.assigned_to = m.id
                JOIN public.reviews v ON v.hotel_id = c.hotel_id AND v.id = c.review_id
                WHERE m.user_id = subject AND c.deleted_at IS NULL AND v.deleted_at IS NULL
                    AND c.status IN ('OPEN','IN_PROGRESS','REOPENED','PENDING_APPROVAL')
            )
        $work$
    """,
    # Include unresolved suspension evidence and the verifier shape accepted by
    # the login worker. Never count a legacy placeholder as usable authority.
    "auth_usable(uuid)": """
        CREATE FUNCTION public.auth_usable(subject uuid)
        RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $usable$
            SELECT public.auth_code_eligible(subject,'PASSWORD_RESET') AND EXISTS (
                SELECT FROM public.users u WHERE u.id = subject
                    AND (get_byte(uuid_send(subject),6) >> 4) = 4 AND (get_byte(uuid_send(subject),8) >> 6) = 2
                    AND octet_length(u.password_hash) <= 128
                    AND CASE WHEN u.password_hash ~
                    '^[$]argon2id[$]v=19[$]m=[1-9][0-9]{4},t=[23],p=1[$][A-Za-z0-9+/]{21}[AQgw][$][A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]$'
                    THEN split_part(split_part(u.password_hash,'m=',2),',',1)::int BETWEEN 19456 AND 65536
                    ELSE false END
            )
        $usable$
    """,
    "auth_manager_count(uuid,uuid)": """
        CREATE FUNCTION public.auth_manager_count(site uuid, excluded uuid)
        RETURNS bigint LANGUAGE sql STABLE SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $managers$
            SELECT count(DISTINCT m.user_id)
            FROM public.hotel_memberships m JOIN public.roles r ON m.role_id = r.id
            JOIN public.hotels h ON h.id = m.hotel_id
            WHERE h.id = site AND h.is_active AND h.deleted_at IS NULL
              AND m.is_active AND r.code = 'HOTEL_MANAGER' AND m.department_id IS NULL
              AND m.user_id IS DISTINCT FROM excluded AND public.auth_usable(m.user_id)
        $managers$
    """,
    # The event UUID is a hotel-specific commitment to a random referral.
    # Keep UUID v4 version/variant bits and 122 random bits. The receipt UUID
    # is independent and can never be exchanged for authority.
    "auth_referral_key(uuid,bytea)": """
        CREATE FUNCTION public.auth_referral_key(site uuid, digest bytea)
        RETURNS uuid LANGUAGE sql IMMUTABLE STRICT SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $key$
            SELECT encode(set_byte(set_byte(b,6,64 | (get_byte(b,6) & 15)),
                                   8,128 | (get_byte(b,8) & 63)), 'hex')::uuid
            FROM (SELECT substr(sha256(uuid_send(site) || digest),1,16) b) k
            WHERE octet_length(digest) = 32
        $key$
    """,
}

AUTH = {
    # Compare a monotonic generation, even if a complete suspension and
    # restoration occurs while Argon2 runs and the verifier hasn't changed.
    "auth_lookup_versioned(text)": """
        CREATE FUNCTION public.auth_lookup_versioned(address text)
        RETURNS TABLE(user_id uuid, verifier text, generation bigint)
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $versioned$
            SELECT a.user_id, a.verifier, (SELECT count(*) FROM public.auth_events e
                WHERE e.subject_user_id = a.user_id AND e.event_type = 'SUSPENSION' AND e.outcome = 'SUCCESS')
            FROM public.auth_lookup(address) a
        $versioned$
    """,
    "auth_session_issue_checked(uuid,text,text,bytea,bytea,uuid,bigint)": """
        CREATE FUNCTION public.auth_session_issue_checked(subject uuid, address text, expected text,
            digest bytea, previous bytea, request_ref uuid, generation bigint)
        RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $checked$
        DECLARE issued uuid;
        BEGIN
            issued := public.auth_session_issue(subject,address,expected,digest,previous,request_ref);
            IF issued IS NOT NULL AND generation IS DISTINCT FROM (
                SELECT count(*) FROM public.auth_events WHERE subject_user_id = subject
                    AND event_type = 'SUSPENSION' AND outcome = 'SUCCESS'
            ) THEN
                RAISE SQLSTATE 'HS001';
            END IF;
            RETURN issued;
        EXCEPTION WHEN SQLSTATE 'HS001' THEN
            -- Roll back issuance, replacement, eviction and audit even for a direct caller.
            RETURN NULL;
        END
        $checked$
    """,
}

OPERATOR = {
    "auth_refer(uuid,uuid,bytea,uuid,uuid)": """
        CREATE FUNCTION public.auth_refer(subject uuid, site uuid, digest bytea, operator_id uuid, request_ref uuid)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $refer$
        DECLARE stamp timestamptz;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' OR octet_length(digest) <> 32
               OR '00000000-0000-0000-0000-000000000000'::uuid IN (operator_id,request_ref)
            THEN RETURN false; END IF;
            PERFORM FROM public.users WHERE id = subject FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM FROM public.hotels WHERE id = site AND is_active AND deleted_at IS NULL FOR UPDATE;
            IF NOT FOUND OR NOT public.auth_usable(subject) OR EXISTS (
                SELECT FROM public.hotel_memberships WHERE hotel_id = site AND user_id = subject AND is_active
            ) THEN RETURN false; END IF;
            stamp := clock_timestamp();
            IF EXISTS (SELECT FROM public.auth_events WHERE subject_user_id = subject
                       AND (request_id = request_ref OR occurred_at >= stamp))
               OR (SELECT count(*) FROM public.auth_events WHERE subject_user_id = subject
                   AND event_type = 'ENROLLMENT' AND outcome = 'SUCCESS'
                   AND occurred_at > stamp - interval '15 minutes') >= 5
            THEN RETURN false; END IF;
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,
                                           subject_user_id,operator_ref,hotel_id)
            VALUES (public.auth_referral_key(site,digest),stamp,request_ref,'ENROLLMENT','SUCCESS',
                    subject,operator_id,site);
            RETURN true;
        END
        $refer$
    """,
    "auth_suspend(uuid,boolean,uuid,uuid)": """
        CREATE FUNCTION public.auth_suspend(subject uuid, emergency boolean, operator_id uuid, request_ref uuid)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $suspend$
        DECLARE stamp timestamptz;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed'
               OR '00000000-0000-0000-0000-000000000000'::uuid IN (operator_id,request_ref)
            THEN RETURN false; END IF;
            PERFORM FROM public.users WHERE id = subject AND deleted_at IS NULL FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM FROM public.hotels WHERE id IN (
                SELECT hotel_id FROM public.hotel_memberships WHERE user_id = subject
            ) ORDER BY id FOR UPDATE;
            IF EXISTS (SELECT FROM public.auth_events WHERE subject_user_id = subject AND request_id = request_ref)
            THEN RETURN false; END IF;
            IF NOT emergency THEN
                IF public.auth_usable(subject) AND EXISTS (
                    SELECT FROM public.hotel_memberships m JOIN public.roles r ON r.id = m.role_id
                    JOIN public.hotels h ON h.id = m.hotel_id
                    WHERE m.user_id = subject AND m.is_active AND m.department_id IS NULL
                      AND r.code = 'HOTEL_MANAGER' AND h.is_active AND h.deleted_at IS NULL
                      AND public.auth_manager_count(h.id,subject) = 0
                ) THEN RETURN false; END IF;
                -- Local managers settle frozen assignments and repair running work.
                -- Include retained assignments on already closed memberships.
                IF public.auth_unsettled(subject) THEN RETURN false; END IF;
            END IF;
            PERFORM FROM public.auth_tokens WHERE user_id = subject AND used_at IS NULL
                AND revoked_at IS NULL ORDER BY id FOR UPDATE;
            stamp := public.auth_end_sessions(subject,CASE WHEN emergency THEN 'EMERGENCY' ELSE 'SUSPENSION' END);
            UPDATE public.auth_tokens SET revoked_at = greatest(created_at,stamp)
                WHERE user_id = subject AND used_at IS NULL AND revoked_at IS NULL;
            UPDATE public.users SET is_active = false, updated_at = greatest(updated_at,stamp) WHERE id = subject;
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,reason_code,
                                           subject_user_id,operator_ref)
            VALUES (gen_random_uuid(),stamp,request_ref,'SUSPENSION','SUCCESS',
                    CASE WHEN emergency THEN 'EMERGENCY' ELSE 'PLANNED' END,subject,operator_id);
            RETURN true;
        END
        $suspend$
    """,
    "auth_grant_manager(uuid,uuid,integer,uuid,uuid)": """
        CREATE FUNCTION public.auth_grant_manager(subject uuid, site uuid, expected_history integer,
                                                   operator_id uuid, request_ref uuid)
        RETURNS uuid LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $grant_manager$
        DECLARE stamp timestamptz; member uuid; position_id uuid;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' OR expected_history < 0
               OR '00000000-0000-0000-0000-000000000000'::uuid IN (operator_id,request_ref)
            THEN RETURN NULL; END IF;
            PERFORM FROM public.users WHERE id = subject FOR UPDATE;
            IF NOT FOUND THEN RETURN NULL; END IF;
            PERFORM FROM public.hotels WHERE id = site AND is_active AND deleted_at IS NULL FOR UPDATE;
            IF NOT FOUND OR NOT public.auth_usable(subject) OR public.auth_manager_count(site,NULL) <> 0
            THEN RETURN NULL; END IF;
            SELECT id INTO position_id FROM public.roles WHERE code = 'HOTEL_MANAGER';
            IF NOT FOUND OR expected_history <> (
                SELECT count(*) FROM public.hotel_memberships WHERE hotel_id = site AND role_id = position_id
            ) OR EXISTS (
                SELECT FROM public.hotel_memberships WHERE hotel_id = site AND user_id = subject AND is_active
            ) OR EXISTS (SELECT FROM public.auth_events WHERE subject_user_id = subject AND request_id = request_ref)
            THEN RETURN NULL; END IF;
            stamp := clock_timestamp();
            member := gen_random_uuid();
            INSERT INTO public.hotel_memberships(id,user_id,hotel_id,role_id,joined_at,created_at,updated_at)
            VALUES (member,subject,site,position_id,stamp,stamp,stamp);
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,
                                           subject_user_id,operator_ref,hotel_id,membership_id)
            VALUES (gen_random_uuid(),stamp,request_ref,
                    CASE WHEN expected_history = 0 THEN 'HOTEL_BOOTSTRAP' ELSE 'HOTEL_RECOVERY' END,
                    'SUCCESS',subject,operator_id,site,member);
            RETURN member;
        END
        $grant_manager$
    """,
    "auth_reinstate(uuid,uuid,uuid[],uuid,uuid)": """
        CREATE FUNCTION public.auth_reinstate(subject uuid, suspension_ref uuid, reviewed uuid[],
                                               operator_id uuid, request_ref uuid)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $reinstate$
        DECLARE stamp timestamptz;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed'
               OR '00000000-0000-0000-0000-000000000000'::uuid IN (operator_id,request_ref,suspension_ref)
            THEN RETURN false; END IF;
            PERFORM FROM public.users WHERE id = subject AND NOT is_active
                AND activated_at IS NOT NULL AND deleted_at IS NULL FOR UPDATE;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM FROM public.hotels WHERE id IN (
                SELECT hotel_id FROM public.hotel_memberships WHERE user_id = subject
            ) ORDER BY id FOR UPDATE;
            -- Immutable membership IDs identify the reviewed role and department.
            -- Reject omissions, duplicates, stale approvals and broken parents.
            IF ARRAY(SELECT id FROM public.hotel_memberships WHERE user_id = subject AND is_active ORDER BY id)
               IS DISTINCT FROM ARRAY(SELECT id FROM unnest(reviewed) id ORDER BY id)
               OR EXISTS (
                   SELECT FROM public.hotel_memberships m JOIN public.hotels h ON h.id = m.hotel_id
                   JOIN public.roles r ON r.id = m.role_id
                   LEFT JOIN public.departments d ON d.id = m.department_id AND d.hotel_id = h.id
                   WHERE m.user_id = subject AND m.is_active AND (
                       NOT h.is_active OR h.deleted_at IS NOT NULL OR NOT (
                           (r.code = 'HOTEL_MANAGER' AND m.department_id IS NULL)
                           OR (r.code IN ('STAFF','RECEPTIONIST','DEPARTMENT_MANAGER')
                               AND d.is_active IS TRUE AND d.deleted_at IS NULL)
                       )
                   )
               )
               OR public.auth_unsettled(subject)
               OR EXISTS (SELECT FROM public.auth_sessions WHERE user_id = subject AND revoked_at IS NULL)
               OR EXISTS (SELECT FROM public.auth_tokens WHERE user_id = subject
                          AND used_at IS NULL AND revoked_at IS NULL)
            THEN RETURN false; END IF;
            stamp := clock_timestamp();
            IF NOT EXISTS (
                SELECT FROM public.auth_events s WHERE s.subject_user_id = subject
                  AND s.event_type = 'SUSPENSION' AND s.outcome = 'SUCCESS'
                  AND s.reason_code IN ('PLANNED','EMERGENCY') AND s.request_id = suspension_ref
                  AND s.operator_ref <> '00000000-0000-0000-0000-000000000000'
                  AND s.occurred_at < stamp AND NOT EXISTS (
                      SELECT FROM public.auth_events e WHERE e.subject_user_id = subject
                        AND e.id <> s.id AND e.outcome = 'SUCCESS'
                        AND e.event_type IN ('SUSPENSION','RESTORATION') AND e.occurred_at >= s.occurred_at
                  )
            ) OR EXISTS (SELECT FROM public.auth_events WHERE subject_user_id = subject AND request_id = request_ref)
            THEN RETURN false; END IF;
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,reason_code,
                                           subject_user_id,operator_ref,hotel_id,membership_id)
            SELECT gen_random_uuid(),stamp,request_ref,'ENROLLMENT','SUCCESS','RESTORE',
                   subject,operator_id,m.hotel_id,m.id
            FROM public.hotel_memberships m WHERE m.user_id = subject AND m.is_active ORDER BY m.hotel_id;
            UPDATE public.users SET is_active = true, updated_at = greatest(updated_at,stamp) WHERE id = subject;
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,reason_code,
                                           subject_user_id,operator_ref)
            VALUES (gen_random_uuid(),stamp,request_ref,'RESTORATION','SUCCESS','RESTORE',subject,operator_id);
            -- Check the resulting identity using the same rule as a new
            -- manager grant. Roll back the entire block on unusable credentials.
            IF NOT public.auth_usable(subject) THEN RAISE SQLSTATE 'HS002'; END IF;
            RETURN true;
        EXCEPTION WHEN SQLSTATE 'HS002' THEN
            RETURN false;
        END
        $reinstate$
    """,
}

BUSINESS = {
    "auth_enroll(uuid,uuid,uuid,bytea,text,uuid)": """
        CREATE FUNCTION public.auth_enroll(binding uuid, manager uuid, site uuid, digest bytea,
                                           position_code text, team uuid)
        RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $enroll$
        DECLARE actor uuid; subject uuid; issued record;
                stamp timestamptz; member uuid; position_id uuid;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN RETURN NULL; END IF;
            SELECT m.user_id INTO actor FROM public.hotel_memberships m JOIN public.roles r ON r.id = m.role_id
                WHERE m.id = manager AND m.hotel_id = site AND m.is_active AND m.department_id IS NULL
                  AND r.code = 'HOTEL_MANAGER' AND public.auth_session_valid(binding,m.user_id);
            IF NOT FOUND THEN RETURN NULL; END IF;
            SELECT * INTO issued FROM public.auth_events
                WHERE id = public.auth_referral_key(site,digest) AND hotel_id = site AND event_type = 'ENROLLMENT'
                  AND outcome = 'SUCCESS' AND reason_code IS NULL;
            IF NOT FOUND THEN RETURN NULL; END IF;
            subject := issued.subject_user_id;
            PERFORM FROM public.users WHERE id IN (actor,subject) ORDER BY id FOR UPDATE;
            PERFORM FROM public.hotels WHERE id = site AND is_active AND deleted_at IS NULL FOR UPDATE;
            IF NOT FOUND OR NOT public.auth_usable(subject) OR NOT EXISTS (
                SELECT FROM public.hotel_memberships m WHERE m.id = manager AND m.is_active AND m.user_id = actor
            ) OR EXISTS (
                SELECT FROM public.hotel_memberships WHERE hotel_id = site AND user_id = subject AND is_active
            ) THEN RETURN NULL; END IF;
            SELECT id INTO position_id FROM public.roles WHERE code = position_code AND (
                (code = 'HOTEL_MANAGER' AND team IS NULL) OR
                (code IN ('RECEPTIONIST','STAFF','DEPARTMENT_MANAGER') AND EXISTS (
                    SELECT FROM public.departments WHERE hotel_id = site AND id = team
                        AND is_active AND deleted_at IS NULL
                ))
            );
            IF NOT FOUND THEN RETURN NULL; END IF;
            stamp := clock_timestamp();
            IF public.auth_session_valid(binding,actor) IS NOT TRUE
               OR stamp < issued.occurred_at OR stamp >= issued.occurred_at + interval '24 hours'
               OR EXISTS (
                   SELECT FROM public.auth_events e WHERE e.subject_user_id = subject
                   AND e.outcome = 'SUCCESS' AND e.id <> issued.id AND (
                       e.request_id = issued.request_id OR
                       (e.occurred_at >= issued.occurred_at AND
                        (e.event_type IN ('SUSPENSION','RESTORATION') OR e.hotel_id = site))
                   )
               )
            THEN RETURN NULL; END IF;
            member := gen_random_uuid();
            INSERT INTO public.hotel_memberships(id,user_id,hotel_id,role_id,department_id,joined_at,created_at,updated_at)
            VALUES (member,subject,site,position_id,team,stamp,stamp,stamp);
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,
                                           subject_user_id,actor_user_id,hotel_id,membership_id)
            VALUES (gen_random_uuid(),stamp,issued.request_id,'MEMBERSHIP_CREATE','SUCCESS',subject,actor,site,member);
            RETURN member;
        END
        $enroll$
    """,
    "auth_membership_event(uuid,uuid,uuid,boolean,uuid)": """
        CREATE FUNCTION public.auth_membership_event(manager uuid, previous uuid, replacement uuid,
                                                       emergency boolean, request_ref uuid)
        RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $event$
        DECLARE closed record; actor uuid; stamp timestamptz;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' OR emergency IS NULL
               OR request_ref IS NULL OR (emergency AND replacement IS NOT NULL)
            THEN RETURN false; END IF;
            -- Evidence only for a row just closed by this transaction.
            SELECT * INTO closed FROM public.hotel_memberships WHERE id = previous AND NOT is_active
                AND xmin = pg_current_xact_id()::xid;
            IF NOT FOUND THEN RETURN false; END IF;
            SELECT m.user_id INTO actor FROM public.hotel_memberships m
                JOIN public.roles r ON r.id = m.role_id JOIN public.hotels h ON h.id = m.hotel_id
                JOIN public.users u ON u.id = m.user_id
                WHERE m.id = manager AND m.hotel_id = closed.hotel_id AND (m.is_active OR manager = previous)
                  AND m.department_id IS NULL AND r.code = 'HOTEL_MANAGER' AND h.is_active
                  AND h.deleted_at IS NULL AND u.is_active AND u.deleted_at IS NULL;
            IF NOT FOUND OR EXISTS (SELECT FROM public.auth_events WHERE membership_id = previous
                AND event_type IN ('MEMBERSHIP_CLOSE','MEMBERSHIP_EMERGENCY') AND outcome = 'SUCCESS')
            THEN RETURN false; END IF;
            IF replacement IS NOT NULL AND (NOT public.auth_usable(closed.user_id) OR NOT EXISTS (
                SELECT FROM public.hotel_memberships m WHERE m.id = replacement AND m.is_active
                  AND m.user_id = closed.user_id AND m.hotel_id = closed.hotel_id
                  AND m.joined_at >= closed.deactivated_at AND m.xmin = pg_current_xact_id()::xid
            )) THEN RETURN false; END IF;
            IF NOT emergency AND closed.department_id IS NULL AND EXISTS (
                SELECT FROM public.roles WHERE id = closed.role_id AND code = 'HOTEL_MANAGER'
            ) AND public.auth_usable(closed.user_id) AND public.auth_manager_count(closed.hotel_id,NULL) = 0
            THEN RETURN false; END IF;
            stamp := clock_timestamp();
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,reason_code,
                                           subject_user_id,actor_user_id,hotel_id,membership_id)
            VALUES (gen_random_uuid(),stamp,request_ref,
                CASE WHEN emergency THEN 'MEMBERSHIP_EMERGENCY' ELSE 'MEMBERSHIP_CLOSE' END,'SUCCESS',
                CASE WHEN emergency THEN 'EMERGENCY' WHEN replacement IS NULL THEN 'PLANNED' ELSE 'REPLACEMENT' END,
                closed.user_id,actor,closed.hotel_id,previous);
            IF replacement IS NOT NULL THEN
                INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,reason_code,
                                               subject_user_id,actor_user_id,hotel_id,membership_id)
                VALUES (gen_random_uuid(),stamp,request_ref,'MEMBERSHIP_REPLACE','SUCCESS','REPLACEMENT',
                        closed.user_id,actor,closed.hotel_id,replacement);
            END IF;
            RETURN true;
        END
        $event$
    """,
}

RECEIPT = "auth_operator_receipt(uuid,uuid,uuid)"
original = parent["OPERATOR"][RECEIPT].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION")
receipt = original.replace("'RESET_ISSUE')", """'RESET_ISSUE','ENROLLMENT','HOTEL_BOOTSTRAP',
                                   'HOTEL_RECOVERY','SUSPENSION','RESTORATION')
                AND (event_type <> 'ENROLLMENT' OR reason_code IS NULL)""")

target = run_path(str(PARENT))["target"]
target["SIGNATURES"][True] = (
    "2709ab1f1fd7c1f9f8b4082d12b9c2e3db60bc67c491954dfb1fcbb790cb3cab",
    "baff92d61a50232a6434206318a98445b0dcf947218e3aa544040f522a6fbd0a",
    "43a638029d53afdf77f781f80cff1076adca1749fa91f5ac2172a9f58f7e90d7",
)
FUNCTIONS = target["FUNCTIONS"]
for role, definitions in (("hotelscope_operator", OPERATOR), ("hotelscope_auth", AUTH),
                          ("hotelscope_app", BUSINESS)):
    FUNCTIONS.update({signature: (role, ddl) for signature, ddl in definitions.items()})
guard = target["guard"]


def upgrade():
    op.execute(SETTINGS)
    op.execute(lock_sql(True))
    op.execute(check_revision(down_revision))
    op.execute(phase_guard(parent["guard"]))
    op.execute(scope_sql(SCOPE))
    op.execute(receipt)
    for signature, ddl in (PRIVATE | OPERATOR | AUTH | BUSINESS).items():
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
    grants = "".join(
        f"GRANT EXECUTE ON FUNCTION public.{signature} TO {FUNCTIONS[signature][0]};\n"
        for signature in OPERATOR | AUTH | BUSINESS
    )
    op.execute(f"""
        DO $grant$
        BEGIN
            IF EXISTS (SELECT FROM pg_namespace n, aclexplode(n.nspacl) g
                       WHERE n.nspname = 'public' AND g.grantee = 'hotelscope_auth'::regrole)
            THEN {grants}
            END IF;
        END
        $grant$
    """)
    op.execute(phase_guard(guard))


def downgrade():
    op.execute(SETTINGS)
    op.execute(lock_sql(True))
    op.execute(check_revision(revision))
    op.execute(guard(True))
    for check in seed_only():
        op.execute(check)
    for signature in reversed(PRIVATE | OPERATOR | AUTH | BUSINESS):
        op.execute(f"DROP FUNCTION public.{signature} RESTRICT")
    op.execute(original)
    op.execute(scope_sql(OLD_SCOPE))
    op.execute(parent["guard"](True))
