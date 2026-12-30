"""Persistent session operations on the unchanged v1.4 tables."""

from pathlib import Path
from runpy import run_path

from alembic import op


revision = "d8b74f213ea6"
down_revision = "c47f1a9e62bd"
branch_labels = None
depends_on = None

# Separate namespaces keep the frozen parent verifier intact.
PARENT = Path(__file__).with_name("c47f1a9e62bd_authentication.py")
parent = run_path(str(PARENT))
SETTINGS = parent["SETTINGS"]
lock_sql = parent["lock_sql"]
check_revision = parent["check_revision"]
seed_only = parent["seed_only"]

PRIVATE = {
    "auth_window_open(timestamptz,timestamptz,timestamptz,timestamptz)": """
        CREATE FUNCTION public.auth_window_open(seen timestamptz, idle timestamptz,
                                                deadline timestamptz, stamp timestamptz)
        RETURNS boolean LANGUAGE sql IMMUTABLE STRICT SECURITY INVOKER
        SET search_path = pg_catalog, pg_temp AS $window$
            SELECT seen <= stamp AND stamp < idle AND stamp < deadline
        $window$
    """,
    "auth_lock_session(bytea,boolean)": """
        CREATE FUNCTION public.auth_lock_session(digest bytea, all_devices boolean)
        RETURNS TABLE(session_ref uuid, subject uuid, stamp timestamptz)
        LANGUAGE plpgsql STRICT SECURITY INVOKER SET search_path = pg_catalog, pg_temp
        AS $locked$
        DECLARE account uuid;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'Session mutations require READ COMMITTED';
            END IF;
            IF octet_length(digest) <> 32 THEN RETURN; END IF;
            SELECT s.user_id INTO account FROM public.auth_sessions s
                WHERE s.token_digest = digest AND s.revoked_at IS NULL;
            IF NOT FOUND THEN RETURN; END IF;
            PERFORM FROM public.users u WHERE u.id = account AND u.is_active
                AND u.activated_at IS NOT NULL AND u.deleted_at IS NULL FOR UPDATE;
            IF NOT FOUND THEN RETURN; END IF;
            PERFORM FROM public.auth_sessions s WHERE s.user_id = account
                AND s.revoked_at IS NULL AND (all_devices OR s.token_digest = digest)
                ORDER BY s.id FOR UPDATE;
            stamp := clock_timestamp();
            RETURN QUERY SELECT s.id, account, stamp FROM public.auth_sessions s
                WHERE s.user_id = account AND s.token_digest = digest AND s.revoked_at IS NULL
                  AND public.auth_window_open(s.last_seen_at,s.idle_expires_at,s.absolute_expires_at,stamp);
        END
        $locked$
    """,
    # Future lifecycle callers must lock the user before codes and supply
    # the corresponding mandatory security event in this transaction.
    "auth_end_sessions(uuid,text)": """
        CREATE FUNCTION public.auth_end_sessions(subject uuid, cause text)
        RETURNS timestamptz LANGUAGE plpgsql STRICT SECURITY INVOKER
        SET search_path = pg_catalog, pg_temp AS $end_all$
        DECLARE stamp timestamptz;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed'
               OR cause NOT IN ('LOGOUT_ALL','PASSWORD_CHANGE','PASSWORD_RESET','SUSPENSION','EMERGENCY')
            THEN RAISE EXCEPTION 'Invalid revocation context'; END IF;
            PERFORM FROM public.users WHERE id = subject FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'Missing revocation subject'; END IF;
            PERFORM FROM public.auth_sessions WHERE user_id = subject AND revoked_at IS NULL
                ORDER BY id FOR UPDATE;
            stamp := clock_timestamp();
            UPDATE public.auth_sessions SET revoked_at = greatest(last_seen_at,stamp),
                revocation_reason = cause WHERE user_id = subject AND revoked_at IS NULL;
            RETURN stamp;
        END
        $end_all$
    """,
}

SESSION = {
    "auth_session_issue(uuid,text,text,bytea,bytea,uuid)": """
        CREATE FUNCTION public.auth_session_issue(subject uuid, address text, expected text,
                                                   digest bytea, previous bytea, request_ref uuid)
        RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $issue$
        DECLARE
            prior_user uuid;
            stamp timestamptz;
            issued uuid;
        BEGIN
            IF current_setting('transaction_isolation') <> 'read committed' THEN
                RAISE EXCEPTION 'Session mutations require READ COMMITTED';
            END IF;
            IF num_nonnulls(subject,address,expected,digest,request_ref) <> 5
               OR length(address) > 254 OR octet_length(expected) > 128
               OR expected !~ '^[$]argon2id[$]v=19[$]m=[1-9][0-9]{4},t=[23],p=1[$][A-Za-z0-9+/]{22}[$][A-Za-z0-9+/]{43}$'
               OR octet_length(digest) <> 32 OR octet_length(previous) <> 32
               OR digest = previous THEN RETURN NULL; END IF;

            -- The presented session may belong to another account.
            SELECT user_id INTO prior_user FROM public.auth_sessions
                WHERE token_digest = previous AND revoked_at IS NULL;
            PERFORM FROM public.users WHERE id IN (subject,prior_user) ORDER BY id FOR UPDATE;
            IF NOT EXISTS (
                SELECT FROM public.users u WHERE u.id = subject AND u.is_active
                  AND u.deleted_at IS NULL AND u.activated_at IS NOT NULL
                  AND lower(u.email) = lower(address) AND u.password_hash = expected
            ) THEN RETURN NULL; END IF;

            PERFORM FROM public.auth_sessions s WHERE s.revoked_at IS NULL
                AND (s.user_id = subject OR (s.user_id = prior_user AND s.token_digest = previous))
                ORDER BY s.user_id, s.id FOR UPDATE;
            stamp := clock_timestamp();
            -- Do not undercount devices during clock regression.
            IF EXISTS (SELECT FROM public.auth_sessions WHERE user_id = subject
                       AND revoked_at IS NULL AND last_seen_at > stamp)
            THEN RETURN NULL; END IF;

            INSERT INTO public.auth_sessions
                (id,user_id,token_digest,created_at,last_seen_at,idle_expires_at,absolute_expires_at)
                VALUES (gen_random_uuid(),subject,digest,stamp,stamp,
                        stamp + interval '30 minutes',stamp + interval '8 hours')
                ON CONFLICT (token_digest) DO NOTHING RETURNING id INTO issued;
            IF NOT FOUND THEN RETURN NULL; END IF;

            UPDATE public.auth_sessions s SET revoked_at = stamp, revocation_reason = 'REPLACEMENT'
                WHERE s.user_id = prior_user AND s.token_digest = previous AND s.revoked_at IS NULL
                  AND public.auth_window_open(s.last_seen_at,s.idle_expires_at,s.absolute_expires_at,stamp)
                  AND EXISTS (SELECT FROM public.users u WHERE u.id = prior_user AND u.is_active
                              AND u.deleted_at IS NULL AND u.activated_at IS NOT NULL);
            IF FOUND THEN
                INSERT INTO public.auth_events
                    (id,occurred_at,request_id,event_type,outcome,reason_code,subject_user_id,actor_user_id)
                    VALUES (gen_random_uuid(),stamp,request_ref,'SESSION_REVOKE','SUCCESS',
                            'REPLACEMENT',prior_user,prior_user);
            END IF;

            -- Retain the four newest previous sessions, including UUID tie breaks.
            WITH evicted AS (
                UPDATE public.auth_sessions SET revoked_at = stamp, revocation_reason = 'CAPACITY'
                WHERE id IN (
                    SELECT s.id FROM public.auth_sessions s WHERE s.user_id = subject
                      AND s.revoked_at IS NULL AND s.id <> issued
                      AND public.auth_window_open(s.last_seen_at,s.idle_expires_at,s.absolute_expires_at,stamp)
                    ORDER BY s.created_at DESC, s.id DESC OFFSET 4
                ) RETURNING user_id
            )
            INSERT INTO public.auth_events
                (id,occurred_at,request_id,event_type,outcome,reason_code,subject_user_id,actor_user_id)
                SELECT gen_random_uuid(),stamp,request_ref,'SESSION_REVOKE','SUCCESS','CAPACITY',
                       user_id,user_id FROM evicted;

            UPDATE public.users SET last_login_at = greatest(created_at,last_login_at,stamp),
                updated_at = greatest(created_at,updated_at,stamp) WHERE id = subject;
            INSERT INTO public.auth_events
                (id,occurred_at,request_id,event_type,outcome,subject_user_id)
                VALUES (gen_random_uuid(),stamp,request_ref,'LOGIN','SUCCESS',subject);
            RETURN issued;
        END
        $issue$
    """,
    "auth_session_lookup(bytea)": """
        CREATE FUNCTION public.auth_session_lookup(digest bytea)
        RETURNS TABLE(session_id uuid, user_id uuid)
        LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $lookup$
            SELECT s.id,s.user_id FROM public.auth_sessions s JOIN public.users u ON u.id = s.user_id
            WHERE octet_length(digest) = 32 AND s.token_digest = digest AND s.revoked_at IS NULL
              AND u.is_active AND u.deleted_at IS NULL AND u.activated_at IS NOT NULL
              AND public.auth_window_open(s.last_seen_at,s.idle_expires_at,s.absolute_expires_at,clock_timestamp())
        $lookup$
    """,
    "auth_session_credential(bytea)": """
        CREATE FUNCTION public.auth_session_credential(digest bytea)
        RETURNS TABLE(user_id uuid, verifier text)
        LANGUAGE sql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $credential$
            SELECT u.id,u.password_hash FROM public.auth_session_lookup(digest) s
            JOIN public.users u ON u.id = s.user_id
        $credential$
    """,
    "auth_session_touch(bytea)": """
        CREATE FUNCTION public.auth_session_touch(digest bytea)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $touch$
        DECLARE live record;
        BEGIN
            SELECT * INTO live FROM public.auth_lock_session(digest,false);
            IF NOT FOUND THEN RETURN false; END IF;
            UPDATE public.auth_sessions SET last_seen_at = live.stamp,
                idle_expires_at = least(live.stamp + interval '30 minutes',absolute_expires_at)
                WHERE id = live.session_ref;
            RETURN FOUND;
        END
        $touch$
    """,
    "auth_session_logout(bytea,uuid)": """
        CREATE FUNCTION public.auth_session_logout(digest bytea, request_ref uuid)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $logout$
        DECLARE live record;
        BEGIN
            SELECT * INTO live FROM public.auth_lock_session(digest,false);
            IF NOT FOUND THEN RETURN false; END IF;
            UPDATE public.auth_sessions SET revoked_at = live.stamp, revocation_reason = 'LOGOUT'
                WHERE id = live.session_ref;
            INSERT INTO public.auth_events
                (id,occurred_at,request_id,event_type,outcome,subject_user_id,actor_user_id)
                VALUES (gen_random_uuid(),live.stamp,request_ref,'LOGOUT','SUCCESS',live.subject,live.subject);
            RETURN true;
        END
        $logout$
    """,
    "auth_session_logout_all(bytea,uuid,text,uuid)": """
        CREATE FUNCTION public.auth_session_logout_all(digest bytea, subject uuid, expected text, request_ref uuid)
        RETURNS boolean LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $logout_all$
        DECLARE live record;
        BEGIN
            SELECT * INTO live FROM public.auth_lock_session(digest,true);
            IF NOT FOUND OR live.subject <> subject OR NOT EXISTS (
                SELECT FROM public.users u WHERE u.id = subject AND u.password_hash = expected
            ) THEN RETURN false; END IF;
            INSERT INTO public.auth_events
                (id,occurred_at,request_id,event_type,outcome,subject_user_id,actor_user_id)
                VALUES (gen_random_uuid(),public.auth_end_sessions(subject,'LOGOUT_ALL'),request_ref,
                        'LOGOUT_ALL','SUCCESS',subject,subject);
            RETURN true;
        END
        $logout_all$
    """,
}

# Freeze all three PG17 representations, in the same order as the parent.
target = run_path(str(PARENT))
target["SIGNATURES"][True] = (
    "e5b5cda9cdbee372be3fb468f9952a281c6bdcb94fa07534e6c2d1e39c5fb471",
    "568f5d8501215e9c6186ed30f26ce684687a2964ace29557d67a7be45bb62b26",
    "e1030cb2d84360a1c02334a28f54dc6f11c1a9ab4cfa1921b5ee627ec68939d5",
)
FUNCTIONS = target["FUNCTIONS"]
FUNCTIONS.update({signature: ("hotelscope_auth", ddl) for signature, ddl in SESSION.items()})
guard = target["guard"]


def phase_guard(verifier, *, grant=False):
    # Offline scripts decide on the destination. The hint only selects a
    # branch. Both branches verify the entire catalog and all privileges.
    grants = "".join(
        f"GRANT EXECUTE ON FUNCTION public.{signature} TO hotelscope_auth;\n"
        for signature in SESSION
    ) if grant else ""
    return f"""
    DO $phase$
    BEGIN
        IF EXISTS (SELECT FROM pg_namespace n, aclexplode(n.nspacl) g
                   WHERE n.nspname = 'public' AND g.grantee = 'hotelscope_auth'::regrole) THEN
            {grants}
            EXECUTE $released$ {verifier(True, True)} $released$;
        ELSE
            EXECUTE $staged$ {verifier(True)} $staged$;
        END IF;
    END
    $phase$
    """


def upgrade():
    op.execute(SETTINGS)
    op.execute(lock_sql(True))
    op.execute(check_revision(down_revision))
    op.execute(phase_guard(parent["guard"]))
    for signature, ddl in (PRIVATE | SESSION).items():
        op.execute(ddl)
        op.execute(f"REVOKE ALL ON FUNCTION public.{signature} FROM PUBLIC")
    op.execute(phase_guard(guard, grant=True))


def downgrade():
    op.execute(SETTINGS)
    op.execute(lock_sql(True))
    op.execute(check_revision(revision))
    op.execute(guard(True))  # Requires prior detach.
    for check in seed_only():
        op.execute(check)
    for signature in reversed(PRIVATE | SESSION):
        op.execute(f"DROP FUNCTION public.{signature} RESTRICT")
    op.execute(parent["guard"](True))
