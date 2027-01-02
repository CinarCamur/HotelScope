"""Provision baseline roles or explicitly stage the v1.4 privilege transition."""

import os
import runpy
import sys
from contextlib import contextmanager
from uuid import UUID

import psycopg
from psycopg import sql


@contextmanager
def connect(user: str, password: str, database: str | None = None):
    database = database or os.environ["POSTGRES_DB"]
    with psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        dbname=database,
        user=user,
        password=password,
        require_auth="scram-sha-256",
        connect_timeout=5,
    ) as conn:
        identity = conn.execute("SELECT session_user, current_user, current_database()").fetchone()
        if identity != (user, user, database):
            sys.exit("Unexpected database login identity.")
        yield conn


def ensure_login(conn: psycopg.Connection, name: str, password: str, *, create: bool) -> None:
    role = conn.execute(
        """
        SELECT rolcanlogin AND NOT (rolsuper OR rolcreatedb OR rolcreaterole
            OR rolreplication OR rolbypassrls OR EXISTS (
                SELECT FROM pg_auth_members WHERE pg_roles.oid IN (member, roleid)
            ))
        FROM pg_roles WHERE rolname = %s
        """,
        (name,),
    ).fetchone()
    if role is not None:
        if not role[0]:
            sys.exit(f"Unsafe existing role {name}. Review its privileges before startup.")
        # Validate the supplied password instead of changing an existing login.
        with connect(name, password):
            return

    if not create:
        sys.exit(f"Missing prepared login {name}.")
    verifier = conn.pgconn.encrypt_password(
        password.encode(), name.encode(), b"scram-sha-256"
    )
    conn.execute(
        sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
            sql.Identifier(name), sql.Literal(verifier.decode())
        )
    )


def authentication(conn, phase, credentials):
    # Run the frozen catalog verifier in the admin transaction under the actual
    # object owner. Only the database owner performs schema-level grants.
    version = runpy.run_path("alembic/versions/c47f1a9e62bd_authentication.py")
    passwords = {
        "hotelscope_auth": os.getenv("AUTH_PASSWORD"),
        "hotelscope_operator": os.getenv("OPERATOR_PASSWORD"),
    }
    configured = (*credentials, *passwords.values())
    if not all(configured) or len(set(configured)) != 5:
        sys.exit("Five distinct database passwords are required for authentication provisioning.")
    target = phase != "prepare"
    conn.execute(version["SETTINGS"])
    conn.execute(version["lock_sql"](target))
    if target:
        installed = conn.execute("SELECT version_num FROM public.alembic_version").fetchall()
        if installed == [("d8b74f213ea6",)]:
            version = runpy.run_path("alembic/versions/d8b74f213ea6_session_functions.py")
        elif installed == [("e2a19d3b745c",)]:
            version = runpy.run_path("alembic/versions/e2a19d3b745c_password_change.py")
        elif installed == [("f46a7c31b902",)]:
            version = runpy.run_path("alembic/versions/f46a7c31b902_account_codes.py")
        elif installed == [("ab62d509fc81",)]:
            version = runpy.run_path("alembic/versions/ab62d509fc81_administration.py")
        elif installed == [("b71c49e60ad2",)]:
            version = runpy.run_path("alembic/versions/b71c49e60ad2_lifecycle.py")
    conn.execute(version["check_revision"](version["revision" if target else "down_revision"]))
    for name, password in passwords.items():
        ensure_login(conn, name, password, create=not target)
    if not target:
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO hotelscope_auth, hotelscope_operator")
                     .format(sql.Identifier(conn.info.dbname)))

    released = conn.execute("""
        SELECT EXISTS (SELECT FROM pg_namespace n, aclexplode(n.nspacl) g
            WHERE n.nspname = 'public' AND g.grantee IN
                ('hotelscope_auth'::regrole, 'hotelscope_operator'::regrole))
    """).fetchone()[0]
    if (phase in ("prepare", "staged") and released) or (phase == "verify" and not released):
        sys.exit("Unexpected release phase. Check the database revision and schema ACL.")
    conn.execute("SET LOCAL ROLE hotelscope_migrator")
    conn.execute(version["guard"](target, released))
    if not target or phase in ("verify", "staged"):
        return
    enable = phase == "release"
    if not enable:
        for check in version["seed_only"]():
            conn.execute(check)
    if enable == released:
        return
    for signature, (role, _) in version["FUNCTIONS"].items():
        # Only frozen signatures and role names from this revision.
        statement = "GRANT EXECUTE ON FUNCTION public.{} TO {}" if enable else (
            "REVOKE EXECUTE ON FUNCTION public.{} FROM {}")
        conn.execute(statement.format(signature, role))
    conn.execute("RESET ROLE")
    if enable:
        conn.execute("GRANT USAGE ON SCHEMA public TO hotelscope_auth, hotelscope_operator")
    else:
        conn.execute("REVOKE USAGE ON SCHEMA public FROM hotelscope_auth, hotelscope_operator")
    conn.execute("SET LOCAL ROLE hotelscope_migrator")
    conn.execute(version["guard"](True, enable))


def recover(source, credentials, destination, state, operator=None):
    """Open a quarantined same-cluster copy only after validation and invalidation."""
    if not destination or destination == source.info.dbname or state not in ("v13", "staged", "released"):
        sys.exit("Specify a distinct recovery database and its archived state.")
    if state == "v13" and operator is not None:
        sys.exit("Only v1.4 recovery accepts an operator reference.")
    if state != "v13":
        try:
            operator = UUID(operator or "")
        except ValueError:
            sys.exit("Supply the verified recovery operator UUID.")
        if not operator.int:
            sys.exit("The recovery operator reference cannot be nil.")
    # Existing logins are cluster-wide. Check them against the configured source
    # while the target refuses all non-owner connections, even during recovery.
    with connect(source.info.user, credentials[0], destination) as conn:
        closed = conn.execute("""
            SELECT datdba = current_user::regrole AND datacl IS NOT NULL
                AND NOT EXISTS (SELECT FROM aclexplode(datacl) WHERE grantee <> datdba)
                AND NOT EXISTS (SELECT FROM pg_stat_activity
                                WHERE datid = d.oid AND pid <> pg_backend_pid())
            FROM pg_database d WHERE datname = current_database()
        """).fetchone()
        if closed != (True,):
            sys.exit("Recovery requires a private, idle database owned by the administrator.")
        database = sql.Identifier(destination)
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO hotelscope_app, hotelscope_migrator")
                     .format(database))
        if state == "v13":
            authentication(conn, "prepare", credentials)
            return
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO hotelscope_auth, hotelscope_operator")
                     .format(database))
        authentication(conn, "verify" if state == "released" else "staged", credentials)
        # The full catalog and phase have passed under exclusive locks. Keep
        # terminal rows intact and record one restore revocation per affected user.
        conn.execute("""
            WITH recovery AS MATERIALIZED (
                SELECT clock_timestamp() AS stamp, gen_random_uuid() AS request
            ), revoked AS (
                UPDATE public.auth_sessions SET revoked_at = greatest(last_seen_at, stamp),
                    revocation_reason = 'RESTORE' FROM recovery
                WHERE revoked_at IS NULL RETURNING user_id
            )
            INSERT INTO public.auth_events
                (id, occurred_at, request_id, event_type, outcome, reason_code, subject_user_id, operator_ref)
            SELECT gen_random_uuid(), stamp, request, 'SESSION_REVOKE', 'SUCCESS', 'RESTORE', user_id, %s
            FROM (SELECT DISTINCT user_id FROM revoked) subjects CROSS JOIN recovery
        """, (operator,))
        conn.execute("""
            UPDATE public.auth_tokens SET revoked_at = greatest(created_at, clock_timestamp())
            WHERE used_at IS NULL AND revoked_at IS NULL
        """)
        revision, = conn.execute("SELECT version_num FROM public.alembic_version").fetchone()
        if revision in ("ab62d509fc81", "b71c49e60ad2"):
            # A backup may precede use or revocation of an operator referral.
            # Burn its correlation ID just as consumption would, without a grant.
            conn.execute("""
                INSERT INTO public.auth_events
                    (id,occurred_at,request_id,event_type,outcome,reason_code,subject_user_id,operator_ref)
                SELECT gen_random_uuid(),clock_timestamp(),e.request_id,'ENROLLMENT','SUCCESS','RESTORE',
                       e.subject_user_id,%s
                FROM public.auth_events e WHERE e.event_type = 'ENROLLMENT' AND e.outcome = 'SUCCESS'
                  AND e.hotel_id IS NOT NULL AND e.reason_code IS NULL AND NOT EXISTS (
                      SELECT FROM public.auth_events x WHERE x.subject_user_id = e.subject_user_id
                          AND x.request_id = e.request_id AND x.outcome = 'SUCCESS' AND x.id <> e.id
                  )
            """, (operator,))


def provision(phase="baseline", *args) -> None:
    admin = os.environ["POSTGRES_USER"]
    password = os.getenv("POSTGRES_PASSWORD")
    app = os.getenv("APP_PASSWORD")
    migrations = os.getenv("MIGRATION_PASSWORD")
    credentials = (password, app, migrations)
    if not all(credentials) or len(set(credentials)) != 3:
        sys.exit("Choose three distinct database passwords in .env.")
    if phase not in ("baseline", "prepare", "release", "verify", "detach", "recover"):
        sys.exit("Unknown provisioning phase.")
    if (phase == "recover" and len(args) not in (2, 3)) or (phase != "recover" and args):
        sys.exit("Usage: provision.py recover DESTINATION v13|staged|released [OPERATOR_UUID]")

    with connect(admin, password) as conn:
        ensure_login(conn, "hotelscope_app", app, create=phase == "baseline")
        ensure_login(conn, "hotelscope_migrator", migrations, create=phase == "baseline")
        if phase == "recover":
            recover(conn, credentials, *args)
            return
        if phase != "baseline":
            authentication(conn, phase, credentials)
            return
        has_version = conn.execute("SELECT to_regclass('public.alembic_version') IS NOT NULL").fetchone()[0]
        installed = conn.execute("SELECT version_num FROM public.alembic_version").fetchall() if has_version else []
        if installed and installed not in ([("a137d82f0c49",)], [("b83c29e41f06",)]):
            authentication(conn, "verify", credentials)
            return
        if conn.execute("SELECT to_regclass('public.auth_sessions') IS NOT NULL").fetchone()[0]:
            sys.exit("Unexpected authentication objects before v1.4. Check the installed revision.")
        database = sql.Identifier(os.environ["POSTGRES_DB"])
        conn.execute(sql.SQL("REVOKE TEMPORARY ON DATABASE {} FROM PUBLIC").format(database))
        conn.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO hotelscope_app, hotelscope_migrator")
            .format(database)
        )
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute("GRANT USAGE ON SCHEMA public TO hotelscope_app")
        conn.execute("GRANT USAGE, CREATE ON SCHEMA public TO hotelscope_migrator")

        # The first scaffold created this table under the administrator.
        owner = conn.execute(
            "SELECT pg_get_userbyid(relowner) FROM pg_class "
            "WHERE oid = to_regclass('public.alembic_version')"
        ).fetchone()
        if owner and owner[0] == admin:
            conn.execute("ALTER TABLE public.alembic_version OWNER TO hotelscope_migrator")
        elif owner and owner[0] != "hotelscope_migrator":
            sys.exit("Unexpected alembic_version owner. Review ownership before startup.")

        if conn.execute(
            """
            SELECT has_schema_privilege('hotelscope_app', 'public', 'CREATE')
                OR has_database_privilege('hotelscope_app', current_database(), 'CREATE')
                OR has_database_privilege('hotelscope_migrator', current_database(), 'CREATE')
                OR has_database_privilege('hotelscope_app', current_database(), 'TEMP')
            """
        ).fetchone()[0]:
            sys.exit("Unexpected DDL privileges. Check existing roles and database ownership.")


if __name__ == "__main__":
    try:
        provision(*sys.argv[1:])
    except psycopg.Error:
        sys.exit("Database setup failed. Check .env and existing database roles. See README.md.")
    print("Database roles ready.")
