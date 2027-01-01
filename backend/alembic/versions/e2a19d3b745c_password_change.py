"""Authenticated password change on the unchanged session tables."""

from pathlib import Path
from runpy import run_path

from alembic import op


revision = "e2a19d3b745c"
down_revision = "d8b74f213ea6"
branch_labels = None
depends_on = None

PARENT = Path(__file__).with_name("d8b74f213ea6_session_functions.py")
parent = run_path(str(PARENT))
SETTINGS = parent["SETTINGS"]
lock_sql = parent["lock_sql"]
check_revision = parent["check_revision"]
seed_only = parent["seed_only"]

SIGNATURE = "auth_password_change(bytea,uuid,text,text,uuid)"
DDL = """
    CREATE FUNCTION public.auth_password_change(digest bytea, subject uuid, expected text,
                                                 replacement text, request_ref uuid)
    RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
    AS $change$
    DECLARE stamp timestamptz;
    BEGIN
        IF current_setting('transaction_isolation') <> 'read committed' THEN
            RAISE EXCEPTION 'Password changes require READ COMMITTED';
        END IF;
        IF octet_length(digest) <> 32 OR octet_length(expected) > 128
           OR octet_length(replacement) > 128 OR replacement = expected
           OR expected !~ '^[$]argon2id[$]v=19[$]m=[1-9][0-9]{4},t=[23],p=1[$][A-Za-z0-9+/]{21}[AQgw][$][A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]$'
           OR replacement !~ '^[$]argon2id[$]v=19[$]m=65536,t=3,p=1[$][A-Za-z0-9+/]{21}[AQgw][$][A-Za-z0-9+/]{42}[AEIMQUYcgkosw048]$'
        THEN RETURN false; END IF;
        IF substring(expected from 'm=([0-9]+)')::int NOT BETWEEN 19456 AND 65536
        THEN RETURN false; END IF;

        PERFORM FROM public.users u WHERE u.id = subject AND u.is_active
            AND u.activated_at IS NOT NULL AND u.deleted_at IS NULL
            AND u.password_hash = expected FOR UPDATE;
        IF NOT FOUND THEN RETURN false; END IF;
        PERFORM FROM public.auth_tokens WHERE user_id = subject
            AND used_at IS NULL AND revoked_at IS NULL ORDER BY id FOR UPDATE;
        PERFORM FROM public.auth_sessions WHERE user_id = subject
            AND revoked_at IS NULL ORDER BY id FOR UPDATE;

        -- Check the same device and both deadlines after all row waits.
        IF NOT EXISTS (SELECT FROM public.auth_session_lookup(digest) WHERE user_id = subject)
        THEN RETURN false; END IF;
        stamp := public.auth_end_sessions(subject,'PASSWORD_CHANGE');
        UPDATE public.users SET password_hash = replacement,
            updated_at = greatest(created_at,updated_at,stamp) WHERE id = subject;
        UPDATE public.auth_tokens SET revoked_at = greatest(created_at,stamp)
            WHERE user_id = subject AND used_at IS NULL AND revoked_at IS NULL;
        INSERT INTO public.auth_events
            (id,occurred_at,request_id,event_type,outcome,subject_user_id,actor_user_id)
            VALUES (gen_random_uuid(),stamp,request_ref,'PASSWORD_CHANGE','SUCCESS',subject,subject);
        RETURN true;
    END
    $change$
"""

# Independent frozen catalog for direct, reparsed v1.3 and fully reparsed installs.
target = run_path(str(PARENT))["target"]
target["SIGNATURES"][True] = (
    "9ad8f224d226952626a77d5b03bad203793f552156189724612575d3651cf39f",
    "ccdd4069ec0f3e845219a002c2a5167ebe222e3111d09ac0065365ba64ca947c",
    "d63f10ae13f0cb0e10864798ff4abb05e40bab815e39152c0fb8ad4149d3a049",
)
FUNCTIONS = target["FUNCTIONS"]
FUNCTIONS[SIGNATURE] = ("hotelscope_auth", DDL)
guard = target["guard"]


def upgrade():
    op.execute(SETTINGS)
    op.execute(lock_sql(True))
    op.execute(check_revision(down_revision))
    op.execute(parent["phase_guard"](parent["guard"]))
    op.execute(DDL)
    op.execute(f"REVOKE ALL ON FUNCTION public.{SIGNATURE} FROM PUBLIC")
    op.execute(f"""
        DO $phase$
        BEGIN
            IF EXISTS (SELECT FROM pg_namespace n, aclexplode(n.nspacl) g
                       WHERE n.nspname = 'public' AND g.grantee = 'hotelscope_auth'::regrole)
            THEN GRANT EXECUTE ON FUNCTION public.{SIGNATURE} TO hotelscope_auth;
            END IF;
        END
        $phase$
    """)
    op.execute(parent["phase_guard"](guard))


def downgrade():
    op.execute(SETTINGS)
    op.execute(lock_sql(True))
    op.execute(check_revision(revision))
    op.execute(guard(True))
    for check in seed_only():
        op.execute(check)
    op.execute(f"DROP FUNCTION public.{SIGNATURE} RESTRICT")
    op.execute(parent["guard"](True))
