"""Provision baseline roles or explicitly stage the v1.4 privilege transition."""

import os
import runpy
import sys

import psycopg
from psycopg import sql


def connect(user: str, password: str) -> psycopg.Connection:
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"],
        dbname=os.environ["POSTGRES_DB"],
        user=user,
        password=password,
        connect_timeout=5,
    )


def ensure_login(conn: psycopg.Connection, name: str, password: str) -> None:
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
    if not all(passwords.values()) or len(set((*credentials, *passwords.values()))) != 5:
        sys.exit("Five distinct database passwords are required for authentication provisioning.")
    target = phase != "prepare"
    conn.execute(version["SETTINGS"])
    conn.execute(version["lock_sql"](target))
    conn.execute(version["check_revision"](version["revision" if target else "down_revision"]))
    for name, password in passwords.items():
        if target and conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone() is None:
            sys.exit("Missing prepared login.")
        ensure_login(conn, name, password)
    if not target:
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO hotelscope_auth, hotelscope_operator")
                     .format(sql.Identifier(os.environ["POSTGRES_DB"])))

    released = conn.execute("""
        SELECT EXISTS (SELECT FROM pg_namespace n, aclexplode(n.nspacl) g
            WHERE n.nspname = 'public' AND g.grantee IN
                ('hotelscope_auth'::regrole, 'hotelscope_operator'::regrole))
    """).fetchone()[0]
    if (not target and released) or (phase == "verify" and not released):
        sys.exit("Unexpected release phase. Check the database revision and schema ACL.")
    conn.execute("SET LOCAL ROLE hotelscope_migrator")
    conn.execute(version["guard"](target, released))
    if not target or phase == "verify":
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


def provision(phase="baseline") -> None:
    admin = os.environ["POSTGRES_USER"]
    password = os.environ["POSTGRES_PASSWORD"]
    app = os.environ["APP_PASSWORD"]
    migrations = os.environ["MIGRATION_PASSWORD"]
    if len({password, app, migrations}) != 3:
        sys.exit("Choose three distinct database passwords in .env.")

    with connect(admin, password) as conn:
        if phase != "baseline":
            if phase not in ("prepare", "release", "verify", "detach"):
                sys.exit("Unknown provisioning phase.")
            authentication(conn, phase, (password, app, migrations))
            return
        ensure_login(conn, "hotelscope_app", app)
        ensure_login(conn, "hotelscope_migrator", migrations)
        has_version = conn.execute("SELECT to_regclass('public.alembic_version') IS NOT NULL").fetchone()[0]
        installed = conn.execute("SELECT version_num FROM public.alembic_version").fetchall() if has_version else []
        if installed and installed not in ([("a137d82f0c49",)], [("b83c29e41f06",)]):
            authentication(conn, "verify", (password, app, migrations))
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
