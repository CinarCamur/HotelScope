"""Shared guards and global fixtures for compose.integrity.yaml only."""

import os
import re

import sqlalchemy as sa

from app import models as m


RUN_ID = os.getenv("INTEGRITY_ID")


def check_url(url, role):
    # Refuse even to connect to the normal Compose service.
    if not (
        re.fullmatch("[0-9a-f]{32}", RUN_ID or "")
        and url.host == "integrity-db"
        and url.database == f"hs_integrity_{RUN_ID}"
        and url.username == role
    ):
        raise RuntimeError("Refusing non-disposable database configuration")


def check_server(conn, role):
    identity = conn.exec_driver_sql("""
        SELECT current_database(), current_user, current_setting('server_version_num')::int / 10000,
               current_setting('hotelscope.integrity_id', true), pg_get_userbyid(datdba)
        FROM pg_database WHERE datname = current_database()
    """).one()
    if identity != (f"hs_integrity_{RUN_ID}", role, 17, RUN_ID, "integrity_admin"):
        raise RuntimeError("Disposable server identity mismatch")


def verified_engine(url, role):
    check_url(url, role)
    engine = sa.create_engine(url, hide_parameters=True)
    try:
        with engine.connect() as conn:
            check_server(conn, role)
    except Exception:
        engine.dispose()
        raise
    return engine


def user(email):
    return m.User(first_name="Test", last_name="Operator", email=email,
                  password_hash="synthetic-non-login")


def hotel():
    return m.Hotel(name="Synthetic", city="Test City", country_code="TR", timezone="UTC")
