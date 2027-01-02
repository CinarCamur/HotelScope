"""Serialize administrative authority and remediate a declared credential compromise."""

from pathlib import Path
from runpy import run_path

from alembic import op


revision = "b71c49e60ad2"
down_revision = "ab62d509fc81"
branch_labels = None
depends_on = None

PARENT = Path(__file__).with_name("ab62d509fc81_administration.py")
parent = run_path(str(PARENT))
codes = parent["parent"]
SETTINGS = parent["SETTINGS"]
lock_sql = parent["lock_sql"]
check_revision = parent["check_revision"]
seed_only = parent["seed_only"]
phase_guard = parent["phase_guard"]


def purpose_sql(upgrade):
    # Preserve the parent catalog's direct vs pg_dump array representation.
    extra = ",'SUSPENDED_RESET'" if upgrade else ""
    return f"""
        ALTER TABLE public.auth_tokens DROP CONSTRAINT ck_auth_tokens_purpose,
            ADD CONSTRAINT ck_auth_tokens_purpose CHECK (purpose IN ('ACTIVATION','PASSWORD_RESET'{extra}));
        DO $purpose$
        BEGIN
            IF EXISTS (SELECT FROM pg_constraint WHERE conrelid = 'public.auth_events'::regclass
                       AND conname = 'ck_auth_events_outcome'
                       AND strpos(pg_get_constraintdef(oid),'ANY (ARRAY[') > 0) THEN
                EXECUTE 'ALTER TABLE public.auth_tokens DROP CONSTRAINT ck_auth_tokens_purpose, '
                    || 'ADD CONSTRAINT ck_auth_tokens_purpose ' ||
                    (SELECT pg_get_constraintdef(oid) FROM pg_constraint
                     WHERE conrelid = 'public.auth_tokens'::regclass AND conname = 'ck_auth_tokens_purpose');
            END IF;
        END
        $purpose$
    """


# Keep the frozen parent lock sets, planned removal checks, membership review,
# session revocation and verifier checks verbatim. Fail on a mismatched source.
def revise(ddl, *changes):
    for old, new in changes:
        if ddl.count(old) != 1:
            raise ValueError("Unexpected parent routine")
        ddl = ddl.replace(old, new)
    return ddl


SUSPEND = "auth_suspend(uuid,boolean,uuid,uuid)"
REINSTATE = "auth_reinstate(uuid,uuid,uuid[],uuid,uuid)"
REFER = "auth_refer(uuid,uuid,bytea,uuid,uuid)"
ENROLL = "auth_enroll(uuid,uuid,uuid,bytea,text,uuid)"
ELIGIBLE = "auth_code_eligible(uuid,text)"
ISSUE = "auth_code_issue(uuid,text,bytea,uuid,uuid)"
PROOF = "auth_code_proof(bytea,text)"
REDEEM = "auth_code_redeem(bytea,text,bytea,text,uuid)"
sessions = codes["parent"]["parent"]
original = (parent["OPERATOR"] | parent["BUSINESS"] | parent["AUTH"]
            | codes["PRIVATE"] | codes["OPERATOR"] | codes["AUTH"]
            | sessions["PRIVATE"] | sessions["SESSION"]
            | {name: ddl for name, (_, ddl) in sessions["parent"]["FUNCTIONS"].items()})


PRIVATE = {
    # All runtime writers already own the subject lock. Logical recovery
    # owns exclusive table locks. No timestamp, transaction ID or UUID sort.
    "auth_order_event()": """
        CREATE FUNCTION public.auth_order_event() RETURNS trigger
        LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $sequence$
        BEGIN
            SELECT coalesce(max(e.lifecycle_order),0) + 1 INTO NEW.lifecycle_order
            FROM public.auth_events e WHERE e.subject_user_id = NEW.subject_user_id;
            RETURN NEW;
        END
        $sequence$
    """,
    "auth_current_suspension(uuid)": """
        CREATE FUNCTION public.auth_current_suspension(subject uuid) RETURNS uuid
        LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $current$
            WITH history AS (
                SELECT * FROM public.auth_events WHERE subject_user_id = subject AND outcome = 'SUCCESS'
                  AND event_type IN ('SUSPENSION','RESTORATION')
            )
            SELECT request_id FROM history s WHERE event_type = 'SUSPENSION'
              AND reason_code IN ('PLANNED','EMERGENCY','COMPROMISE')
              AND operator_ref <> '00000000-0000-0000-0000-000000000000'
              AND request_id <> '00000000-0000-0000-0000-000000000000'
              AND (lifecycle_order = (SELECT max(lifecycle_order) FROM history)
                   OR (lifecycle_order IS NULL AND (SELECT count(*) FROM history) = 1))
              AND NOT EXISTS (SELECT FROM history h WHERE h.request_id = s.request_id AND h.id <> s.id)
        $current$
    """,
    "auth_replacement_required(uuid)": """
        CREATE FUNCTION public.auth_replacement_required(subject uuid) RETURNS boolean
        LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $required$
            SELECT EXISTS (
                SELECT FROM public.auth_events s WHERE s.subject_user_id = subject
                  AND s.event_type = 'SUSPENSION' AND s.outcome = 'SUCCESS' AND s.reason_code = 'COMPROMISE'
                  AND NOT EXISTS (
                      SELECT FROM public.auth_events r WHERE r.subject_user_id = subject
                        AND r.event_type = 'PASSWORD_RESET' AND r.outcome = 'SUCCESS'
                        AND r.reason_code = 'COMPROMISE' AND r.lifecycle_order > coalesce(s.lifecycle_order,0)
                  )
            )
        $required$
    """,
    "auth_apply_suspension(uuid,boolean,uuid,uuid,boolean)": revise(
        original[SUSPEND],
        ("auth_suspend(subject uuid, emergency boolean, operator_id uuid, request_ref uuid)",
         "auth_apply_suspension(subject uuid, emergency boolean, operator_id uuid, request_ref uuid, compromised boolean)"),
        ("SECURITY DEFINER", "SECURITY INVOKER"),
        ("CASE WHEN emergency THEN 'EMERGENCY' ELSE 'PLANNED' END",
         "CASE WHEN compromised THEN 'COMPROMISE' WHEN emergency THEN 'EMERGENCY' ELSE 'PLANNED' END"),
    ),
    "auth_issue_grant(uuid,text,bytea,uuid,uuid,uuid)": """
        CREATE FUNCTION public.auth_issue_grant(subject uuid, kind text, digest bytea,
                                                operator_id uuid, request_ref uuid, suspension_ref uuid)
        RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $issue$
        DECLARE stamp timestamptz; token uuid := gen_random_uuid();
            action text := CASE kind WHEN 'ACTIVATION' THEN 'ACTIVATION_ISSUE'
                                     WHEN 'PASSWORD_RESET' THEN 'RESET_ISSUE'
                                     WHEN 'SUSPENDED_RESET' THEN 'RESET_ISSUE' END;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' OR action IS NULL
               OR octet_length(digest) <> 32
               OR '00000000-0000-0000-0000-000000000000'::uuid IN (operator_id,request_ref)
            THEN RETURN false; END IF;
            PERFORM FROM public.users WHERE id = subject FOR UPDATE;
            IF NOT FOUND OR NOT public.auth_code_eligible(subject,kind)
               OR (kind = 'SUSPENDED_RESET' AND (suspension_ref IS NULL OR
                   public.auth_current_suspension(subject) IS DISTINCT FROM suspension_ref))
            THEN RETURN false; END IF;
            PERFORM FROM public.auth_tokens WHERE user_id = subject AND purpose = kind
                AND used_at IS NULL AND revoked_at IS NULL ORDER BY id FOR UPDATE;
            stamp := clock_timestamp();
            IF EXISTS (SELECT FROM public.auth_events WHERE subject_user_id = subject AND request_id = request_ref)
               OR (SELECT count(*) FROM public.auth_events WHERE subject_user_id = subject
                   AND event_type = action AND outcome = 'SUCCESS'
                   AND occurred_at > stamp - interval '15 minutes') >= 5
            THEN RETURN false; END IF;
            UPDATE public.auth_tokens SET revoked_at = greatest(created_at,stamp)
                WHERE user_id = subject AND purpose = kind AND used_at IS NULL AND revoked_at IS NULL;
            INSERT INTO public.auth_tokens(id,user_id,purpose,token_digest,created_at,expires_at)
                VALUES (token,subject,kind,digest,stamp,stamp +
                    CASE kind WHEN 'ACTIVATION' THEN interval '24 hours' ELSE interval '15 minutes' END);
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id,
                                           operator_ref,reason_code)
                VALUES (token,stamp,request_ref,action,'SUCCESS',subject,operator_id,
                        CASE WHEN kind = 'SUSPENDED_RESET' THEN 'COMPROMISE' END);
            RETURN true;
        END
        $issue$
    """,
}

OPERATOR = {
    "auth_compromise(uuid,uuid,uuid)": """
        CREATE FUNCTION public.auth_compromise(subject uuid, operator_id uuid, request_ref uuid)
        RETURNS boolean LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $compromise$
            SELECT public.auth_apply_suspension(subject,true,operator_id,request_ref,true)
        $compromise$
    """,
    "auth_replacement_issue(uuid,uuid,bytea,uuid,uuid)": """
        CREATE FUNCTION public.auth_replacement_issue(subject uuid, suspension_ref uuid, digest bytea,
                                                      operator_id uuid, request_ref uuid)
        RETURNS boolean LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $replacement$
            SELECT public.auth_issue_grant(subject,'SUSPENDED_RESET',digest,operator_id,request_ref,suspension_ref)
        $replacement$
    """,
}

AUTH = {
    "auth_replacement_credential(bytea)": """
        CREATE FUNCTION public.auth_replacement_credential(digest bytea)
        RETURNS TABLE(proof bytea, verifier text)
        LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $credential$
            SELECT p.value,u.password_hash
            FROM public.auth_tokens t JOIN public.users u ON u.id = t.user_id
            CROSS JOIN (SELECT public.auth_code_proof(digest,'SUSPENDED_RESET') AS value) p
            WHERE t.token_digest = digest AND t.purpose = 'SUSPENDED_RESET'
              AND p.value IS NOT NULL AND octet_length(u.password_hash) <= 128
        $credential$
    """,
}

# A legacy restoration had to be strictly later than all previous
# transitions. Multiple suspensions per restoration could have authorized
# a stale review. Only retain unambiguous completed cycles for active users.
legacy_reset = original[ELIGIBLE].split("WHEN 'PASSWORD_RESET' THEN")[1].split("ELSE false END")[0]
review = original[REINSTATE].split("stamp := clock_timestamp();")[1].split(" OR EXISTS (SELECT FROM public.auth_events")[0]
changed = {
    SUSPEND: """
        CREATE FUNCTION public.auth_suspend(subject uuid, emergency boolean, operator_id uuid, request_ref uuid)
        RETURNS boolean LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $suspend$
            SELECT public.auth_apply_suspension(subject,emergency,operator_id,request_ref,false)
        $suspend$
    """,
    REINSTATE: revise(original[REINSTATE], (review, """
            IF public.auth_current_suspension(subject) IS DISTINCT FROM suspension_ref
               OR public.auth_replacement_required(subject)
              """.rstrip())),
    REFER: revise(
        original[REFER],
        ("(request_id = request_ref OR occurred_at >= stamp)", "request_id = request_ref"),
        ("AND event_type = 'ENROLLMENT' AND outcome = 'SUCCESS'", """AND event_type = 'ENROLLMENT' AND outcome = 'SUCCESS'
                   AND hotel_id IS NOT NULL AND membership_id IS NULL AND reason_code IS NULL"""),
    ),
    ENROLL: revise(
        original[ENROLL],
        ("OR stamp < issued.occurred_at", "OR issued.lifecycle_order IS NULL OR stamp < issued.occurred_at"),
        ("e.occurred_at >= issued.occurred_at", "e.lifecycle_order > issued.lifecycle_order"),
    ),
    ELIGIBLE: revise(original[ELIGIBLE], (legacy_reset, """
                    u.is_active AND u.activated_at IS NOT NULL AND NOT public.auth_replacement_required(subject)
                    AND coalesce((
                        SELECT event_type = 'RESTORATION' AND reason_code IS NOT DISTINCT FROM 'RESTORE'
                        FROM public.auth_events WHERE subject_user_id = subject AND outcome = 'SUCCESS'
                          AND event_type IN ('SUSPENSION','RESTORATION') AND lifecycle_order IS NOT NULL
                        ORDER BY lifecycle_order DESC LIMIT 1
                    ), (
                        WITH history AS (
                            SELECT * FROM public.auth_events WHERE subject_user_id = subject AND outcome = 'SUCCESS'
                              AND event_type IN ('SUSPENSION','RESTORATION')
                        )
                        SELECT count(*) = 0 OR (
                            count(DISTINCT request_id) = count(*) AND count(DISTINCT occurred_at) = count(*)
                            AND bool_and(operator_ref <> '00000000-0000-0000-0000-000000000000'
                                AND request_id <> '00000000-0000-0000-0000-000000000000'
                                AND reason_code IS NOT NULL AND CASE event_type WHEN 'SUSPENSION'
                                    THEN reason_code IN ('PLANNED','EMERGENCY') ELSE reason_code = 'RESTORE' END)
                            AND count(*) FILTER (WHERE event_type = 'SUSPENSION')
                                = count(*) FILTER (WHERE event_type = 'RESTORATION')
                            AND NOT EXISTS (
                                SELECT FROM history r WHERE r.event_type = 'RESTORATION'
                                  AND (SELECT count(*) FROM history s WHERE s.event_type = 'SUSPENSION'
                                       AND s.occurred_at < r.occurred_at)
                                    < (SELECT count(*) FROM history p WHERE p.event_type = 'RESTORATION'
                                       AND p.occurred_at <= r.occurred_at)
                            )
                        ) FROM history
                    ),false)
                WHEN 'SUSPENDED_RESET' THEN
                    NOT u.is_active AND u.activated_at IS NOT NULL
                    AND public.auth_current_suspension(subject) IS NOT NULL
                    AND public.auth_replacement_required(subject)
                """)),
    # Gate the underlying calls so pre-upgrade sessions and credentials
    # cannot bypass a disputed restoration. Keep the independent generation
    # checks in auth_lookup_versioned and auth_session_issue_checked intact.
    **{
        signature: revise(original[signature], (
            "AND u.activated_at IS NOT NULL",
            "AND u.activated_at IS NOT NULL AND public.auth_code_eligible(u.id,'PASSWORD_RESET')",
        ))
        for signature in (
            "auth_lookup(text)", "auth_rehash(uuid,text,text,uuid)", "auth_session_valid(uuid,uuid)",
            "auth_session_lookup(bytea)", "auth_lock_session(bytea,boolean)",
        )
    },
    "auth_session_issue(uuid,text,text,bytea,bytea,uuid)": revise(
        original["auth_session_issue(uuid,text,text,bytea,bytea,uuid)"],
        ("AND lower(u.email) = lower(address)", """AND public.auth_code_eligible(subject,'PASSWORD_RESET')
                  AND lower(u.email) = lower(address)"""),
    ),
    ISSUE: """
        CREATE FUNCTION public.auth_code_issue(subject uuid, kind text, digest bytea,
                                               operator_id uuid, request_ref uuid)
        RETURNS boolean LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $ordinary$
            SELECT public.auth_issue_grant(subject,kind,digest,operator_id,request_ref,NULL)
        $ordinary$
    """,
    PROOF: """
        CREATE FUNCTION public.auth_code_proof(digest bytea, kind text)
        RETURNS bytea LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $proof$
            SELECT sha256(convert_to(jsonb_build_array(t.id,u.id,u.email,u.password_hash,e.id,kind)::text,'UTF8'))
            FROM public.auth_tokens t JOIN public.users u ON u.id = t.user_id
            JOIN public.auth_events e ON e.subject_user_id = u.id AND e.occurred_at = t.created_at
                AND e.event_type = CASE kind WHEN 'ACTIVATION' THEN 'ACTIVATION_ISSUE' ELSE 'RESET_ISSUE' END
                AND e.outcome = 'SUCCESS'
                AND e.reason_code IS NOT DISTINCT FROM CASE WHEN kind = 'SUSPENDED_RESET' THEN 'COMPROMISE' END
                AND (e.id = t.id AND e.lifecycle_order IS NOT NULL
                     OR e.lifecycle_order IS NULL AND kind <> 'SUSPENDED_RESET')
            WHERE octet_length(digest) = 32 AND t.token_digest = digest AND t.purpose = kind
                AND t.used_at IS NULL AND t.revoked_at IS NULL
                AND t.created_at <= clock_timestamp() AND clock_timestamp() < t.expires_at
                AND t.expires_at = t.created_at +
                    CASE kind WHEN 'ACTIVATION' THEN interval '24 hours' ELSE interval '15 minutes' END
                AND public.auth_code_eligible(u.id,kind)
                AND NOT EXISTS (
                    SELECT FROM public.auth_events other WHERE other.subject_user_id = u.id
                      AND other.outcome = 'SUCCESS' AND other.id <> e.id AND other.event_type IN
                          (e.event_type,'SUSPENSION','RESTORATION','PASSWORD_CHANGE','PASSWORD_RESET')
                      AND CASE WHEN e.lifecycle_order IS NULL
                          THEN other.lifecycle_order IS NOT NULL OR other.occurred_at >= t.created_at
                          ELSE other.lifecycle_order > e.lifecycle_order END)
        $proof$
    """,
    REDEEM: revise(
        original[REDEEM],
        ("kind NOT IN ('ACTIVATION','PASSWORD_RESET')", "kind NOT IN ('ACTIVATION','PASSWORD_RESET','SUSPENDED_RESET')"),
        ("IF kind = 'PASSWORD_RESET' THEN\n                PERFORM FROM", "IF kind <> 'ACTIVATION' THEN\n                PERFORM FROM"),
        ("IF kind = 'PASSWORD_RESET' THEN\n                PERFORM public", "IF kind <> 'ACTIVATION' THEN\n                PERFORM public"),
        ("stamp := clock_timestamp();", """IF kind = 'SUSPENDED_RESET' AND EXISTS (
                SELECT FROM public.users WHERE id = subject AND password_hash = replacement
            ) THEN RETURN false; END IF;
            stamp := clock_timestamp();"""),
        ("""event_type,outcome,subject_user_id)
                VALUES (gen_random_uuid(),stamp,request_ref,kind,'SUCCESS',subject);""",
         """event_type,outcome,subject_user_id,reason_code)
                VALUES (gen_random_uuid(),stamp,request_ref,
                        CASE WHEN kind = 'ACTIVATION' THEN kind ELSE 'PASSWORD_RESET' END,'SUCCESS',subject,
                        CASE WHEN kind = 'SUSPENDED_RESET' THEN 'COMPROMISE' END);"""),
    ),
}

target = run_path(str(PARENT))["target"]
# Direct, reloaded v1.3, reloaded v1.4 parent, and reloaded head.
# The last also reparses the trigger WHEN expression into array casts.
target["SIGNATURES"][True] = (
    "010de78c9bba2c521b071e5616fa117a94339cd356795921ffdc8ffdb465c252",
    "679c64ca2a05863903095825fd0edc74409975a0a87cd87c7c061ddefea70196",
    "4b38155939ae63b2c7cfc3cc16b8bbee787a875962450481f8c8ed2180fea119",
    "df7e2ef8b71251744038ea087cbe7ebfe0034980b8f253575715c11673c02f37",
)
FUNCTIONS = target["FUNCTIONS"]
for role, definitions in (("hotelscope_operator", OPERATOR), ("hotelscope_auth", AUTH)):
    FUNCTIONS.update({signature: (role, ddl) for signature, ddl in definitions.items()})
guard = target["guard"]


def upgrade():
    op.execute(SETTINGS)
    op.execute(lock_sql(True))
    op.execute(check_revision(down_revision))
    op.execute(phase_guard(parent["guard"]))
    op.execute(purpose_sql(True))
    op.execute("""
        ALTER TABLE public.auth_events ADD COLUMN lifecycle_order bigint;
        CREATE UNIQUE INDEX uq_auth_events_lifecycle ON public.auth_events(subject_user_id,lifecycle_order)
            WHERE lifecycle_order IS NOT NULL
    """)
    for signature, ddl in (PRIVATE | OPERATOR | AUTH).items():
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER order_lifecycle BEFORE INSERT ON public.auth_events
        FOR EACH ROW WHEN (NEW.outcome = 'SUCCESS' AND NEW.event_type IN (
            'SUSPENSION','RESTORATION','ENROLLMENT','MEMBERSHIP_CREATE','MEMBERSHIP_CLOSE',
            'MEMBERSHIP_REPLACE','MEMBERSHIP_EMERGENCY','HOTEL_BOOTSTRAP','HOTEL_RECOVERY',
            'ACTIVATION_ISSUE','RESET_ISSUE','PASSWORD_CHANGE','PASSWORD_RESET'
        )) EXECUTE FUNCTION public.auth_order_event()
    """)
    for ddl in changed.values():
        op.execute(ddl.replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    grants = "".join(
        f"GRANT EXECUTE ON FUNCTION public.{signature} TO {FUNCTIONS[signature][0]};\n"
        for signature in OPERATOR | AUTH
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
    for signature in changed:
        op.execute(original[signature].replace("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION"))
    op.execute("DROP TRIGGER order_lifecycle ON public.auth_events")
    for signature in reversed(PRIVATE | OPERATOR | AUTH):
        op.execute(f"DROP FUNCTION public.{signature} RESTRICT")
    op.execute("DROP INDEX public.uq_auth_events_lifecycle")
    op.execute("ALTER TABLE public.auth_events DROP COLUMN lifecycle_order RESTRICT")
    op.execute(purpose_sql(False))
    op.execute(parent["guard"](True))
