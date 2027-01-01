"""Trusted issuance and employee redemption on the existing authentication tables."""

from pathlib import Path
from runpy import run_path

from alembic import op


revision = "f46a7c31b902"
down_revision = "e2a19d3b745c"
branch_labels = None
depends_on = None

PARENT = Path(__file__).with_name("e2a19d3b745c_password_change.py")
parent = run_path(str(PARENT))
SETTINGS = parent["SETTINGS"]
lock_sql = parent["lock_sql"]
check_revision = parent["check_revision"]
seed_only = parent["seed_only"]
phase_guard = parent["parent"]["phase_guard"]

PRIVATE = {
    "auth_code_eligible(uuid,text)": """
        CREATE FUNCTION public.auth_code_eligible(subject uuid, kind text)
        RETURNS boolean LANGUAGE sql STABLE STRICT SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $eligible$
            SELECT EXISTS (
                SELECT FROM public.users u
                WHERE u.id = subject AND u.deleted_at IS NULL AND CASE kind
                WHEN 'ACTIVATION' THEN
                    NOT u.is_active AND u.activated_at IS NULL AND u.last_login_at IS NULL
                    AND NOT EXISTS (SELECT FROM public.hotel_memberships WHERE user_id = subject)
                    AND NOT EXISTS (SELECT FROM public.auth_sessions WHERE user_id = subject)
                    -- Only a newly provisioned identity. No inferred legacy enrollment,
                    -- reinstatement or ambiguous history, even if still inactive.
                    AND (SELECT count(*) = 1 AND bool_and(event_type = 'ACCOUNT_CREATE'
                             AND occurred_at = u.created_at AND operator_ref <> uuid_nil.value
                             AND request_id <> uuid_nil.value AND reason_code IS NULL)
                         FROM public.auth_events
                         CROSS JOIN (VALUES ('00000000-0000-0000-0000-000000000000'::uuid)) uuid_nil(value)
                         WHERE subject_user_id = subject AND outcome = 'SUCCESS'
                           AND event_type <> 'ACTIVATION_ISSUE')
                WHEN 'PASSWORD_RESET' THEN
                    u.is_active AND u.activated_at IS NOT NULL
                    AND NOT EXISTS (
                        SELECT FROM public.auth_events s WHERE s.subject_user_id = subject
                          AND s.event_type = 'SUSPENSION' AND s.outcome = 'SUCCESS'
                          AND NOT EXISTS (
                              SELECT FROM public.auth_events r WHERE r.subject_user_id = subject
                                AND r.event_type = 'RESTORATION' AND r.outcome = 'SUCCESS'
                                AND r.occurred_at > s.occurred_at))
                ELSE false END
            )
        $eligible$
    """,
}

OPERATOR = {
    "auth_code_issue(uuid,text,bytea,uuid,uuid)": """
        CREATE FUNCTION public.auth_code_issue(subject uuid, kind text, digest bytea,
                                               operator_id uuid, request_ref uuid)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $issue$
        DECLARE stamp timestamptz;
            action text := CASE kind WHEN 'ACTIVATION' THEN 'ACTIVATION_ISSUE'
                                     WHEN 'PASSWORD_RESET' THEN 'RESET_ISSUE' END;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' OR action IS NULL
               OR octet_length(digest) <> 32 OR operator_id = '00000000-0000-0000-0000-000000000000'
               OR request_ref = '00000000-0000-0000-0000-000000000000'
            THEN RETURN false; END IF;
            PERFORM FROM public.users WHERE id = subject FOR UPDATE;
            IF NOT FOUND OR NOT public.auth_code_eligible(subject,kind) THEN RETURN false; END IF;
            PERFORM FROM public.auth_tokens WHERE user_id = subject AND purpose = kind
                AND used_at IS NULL AND revoked_at IS NULL ORDER BY id FOR UPDATE;
            stamp := clock_timestamp();
            IF EXISTS (SELECT FROM public.auth_events WHERE subject_user_id = subject
                       AND (request_id = request_ref OR occurred_at >= stamp))
               OR (SELECT count(*) FROM public.auth_events WHERE subject_user_id = subject
                   AND event_type = action AND outcome = 'SUCCESS'
                   AND occurred_at > stamp - interval '15 minutes') >= 5
            THEN RETURN false; END IF;

            UPDATE public.auth_tokens SET revoked_at = greatest(created_at,stamp)
                WHERE user_id = subject AND purpose = kind AND used_at IS NULL AND revoked_at IS NULL;
            INSERT INTO public.auth_tokens(id,user_id,purpose,token_digest,created_at,expires_at)
                VALUES (gen_random_uuid(),subject,kind,digest,stamp,stamp +
                    CASE kind WHEN 'ACTIVATION' THEN interval '24 hours' ELSE interval '15 minutes' END);
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id,operator_ref)
                VALUES (gen_random_uuid(),stamp,request_ref,action,'SUCCESS',subject,operator_id);
            RETURN true;
        END
        $issue$
    """,
    "auth_operator_receipt(uuid,uuid,uuid)": """
        CREATE FUNCTION public.auth_operator_receipt(subject uuid, operator_id uuid, request_ref uuid)
        RETURNS text LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $receipt$
            SELECT event_type::text FROM public.auth_events WHERE subject_user_id = subject
                AND operator_ref = operator_id AND request_id = request_ref AND outcome = 'SUCCESS'
                AND event_type IN ('ACCOUNT_CREATE','ACTIVATION_ISSUE','RESET_ISSUE')
        $receipt$
    """,
}

AUTH = {
    "auth_code_proof(bytea,text)": """
        CREATE FUNCTION public.auth_code_proof(digest bytea, kind text)
        RETURNS bytea LANGUAGE sql STABLE STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $proof$
            SELECT sha256(convert_to(jsonb_build_array(t.id,u.id,u.email,u.password_hash,e.id)::text,'UTF8'))
            FROM public.auth_tokens t JOIN public.users u ON u.id = t.user_id
            JOIN public.auth_events e ON e.subject_user_id = u.id AND e.occurred_at = t.created_at
                AND e.event_type = CASE kind WHEN 'ACTIVATION' THEN 'ACTIVATION_ISSUE' ELSE 'RESET_ISSUE' END
                AND e.outcome = 'SUCCESS' AND e.reason_code IS NULL
            WHERE octet_length(digest) = 32 AND t.token_digest = digest AND t.purpose = kind
                AND t.used_at IS NULL AND t.revoked_at IS NULL
                AND t.created_at <= clock_timestamp() AND clock_timestamp() < t.expires_at
                AND t.expires_at = t.created_at +
                    CASE kind WHEN 'ACTIVATION' THEN interval '24 hours' ELSE interval '15 minutes' END
                AND public.auth_code_eligible(u.id,kind)
                AND NOT EXISTS (
                    SELECT FROM public.auth_events other WHERE other.subject_user_id = u.id
                      AND other.outcome = 'SUCCESS' AND other.occurred_at >= t.created_at
                      AND other.id <> e.id AND other.event_type IN
                          (e.event_type,'SUSPENSION','RESTORATION','PASSWORD_CHANGE','PASSWORD_RESET'))
        $proof$
    """,
    "auth_code_redeem(bytea,text,bytea,text,uuid)": """
        CREATE FUNCTION public.auth_code_redeem(digest bytea, kind text, proof bytea,
                                                replacement text, request_ref uuid)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $redeem$
        DECLARE subject uuid; stamp timestamptz;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed'
               OR kind NOT IN ('ACTIVATION','PASSWORD_RESET') OR octet_length(digest) <> 32
               OR octet_length(proof) <> 32 OR octet_length(replacement) > 128
               OR replacement !~ '^[$]argon2id[$]v=19[$]m=65536,t=3,p=1[$][A-Za-z0-9+/]{21}[AQgw][$][A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]$'
            THEN RETURN false; END IF;

            SELECT user_id INTO subject FROM public.auth_tokens WHERE token_digest = digest AND purpose = kind;
            IF NOT FOUND THEN RETURN false; END IF;
            PERFORM FROM public.users WHERE id = subject FOR UPDATE;
            PERFORM FROM public.auth_tokens WHERE user_id = subject
                AND used_at IS NULL AND revoked_at IS NULL ORDER BY id FOR UPDATE;
            IF kind = 'PASSWORD_RESET' THEN
                PERFORM FROM public.auth_sessions WHERE user_id = subject
                    AND revoked_at IS NULL ORDER BY id FOR UPDATE;
            END IF;
            IF public.auth_code_proof(digest,kind) IS DISTINCT FROM proof THEN RETURN false; END IF;
            stamp := clock_timestamp();
            UPDATE public.auth_tokens SET used_at = stamp WHERE user_id = subject AND purpose = kind
                AND token_digest = digest AND used_at IS NULL AND revoked_at IS NULL
                AND created_at <= stamp AND stamp < expires_at;
            IF NOT FOUND THEN RETURN false; END IF;

            UPDATE public.auth_tokens SET revoked_at = greatest(created_at,stamp)
                WHERE user_id = subject AND used_at IS NULL AND revoked_at IS NULL;
            IF kind = 'PASSWORD_RESET' THEN
                PERFORM public.auth_end_sessions(subject,'PASSWORD_RESET');
                UPDATE public.users SET password_hash = replacement, updated_at = greatest(updated_at,stamp)
                    WHERE id = subject;
            ELSE
                UPDATE public.users SET password_hash = replacement, activated_at = stamp, is_active = true,
                    updated_at = greatest(updated_at,stamp) WHERE id = subject;
            END IF;
            INSERT INTO public.auth_events(id,occurred_at,request_id,event_type,outcome,subject_user_id)
                VALUES (gen_random_uuid(),stamp,request_ref,kind,'SUCCESS',subject);
            RETURN true;
        END
        $redeem$
    """,
}

target = run_path(str(PARENT))["target"]
target["SIGNATURES"][True] = (
    "4b3cd52e03f2ca1e7e6e07bd7c90295153f0bae73e4bcd60193b4816f5e43553",
    "570d53ea496a339d9a2f3950baa68f6fcdcf8d70be870904a5d556273f1088bb",
    "c719b5b68bc3a5cbbe74cc51040403474d4d819533cf3b738f624b0e97596141",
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
    for signature, ddl in (PRIVATE | OPERATOR | AUTH).items():
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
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
    for signature in reversed(PRIVATE | OPERATOR | AUTH):
        op.execute(f"DROP FUNCTION public.{signature} RESTRICT")
    op.execute(parent["guard"](True))
