"""Initialize the two local login roles without rotating existing passwords."""

import os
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
                SELECT FROM pg_auth_members WHERE member = pg_roles.oid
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


def provision() -> None:
    admin = os.environ["POSTGRES_USER"]
    password = os.environ["POSTGRES_PASSWORD"]
    app = os.environ["APP_PASSWORD"]
    migrations = os.environ["MIGRATION_PASSWORD"]
    if len({password, app, migrations}) != 3:
        sys.exit("Choose three distinct database passwords in .env.")

    with connect(admin, password) as conn:
        ensure_login(conn, "hotelscope_app", app)
        ensure_login(conn, "hotelscope_migrator", migrations)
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
        provision()
    except psycopg.Error:
        sys.exit("Database setup failed. Check .env and existing database roles. See README.md.")
    print("Database roles ready.")
