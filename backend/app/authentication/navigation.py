"""Navigation only. No authorization or activity renewal."""

import asyncio

from sqlalchemy import text

from app.business.actors import principal_id
from app.business.sessions import sessions

from .credentials import InvalidCredentials
from .sessions import _SessionIdentity


_NAVIGATION = text("""
    SELECT u.first_name, u.last_name, choices.*
    FROM public.users u
    LEFT JOIN (
        SELECT m.user_id, h.id AS hotel_id, h.name AS hotel_name,
               r.code AS role_code, d.id AS department_id, d.name AS department_name
        FROM public.hotel_memberships m
        JOIN public.hotels h ON h.id = m.hotel_id AND h.is_active AND h.deleted_at IS NULL
        JOIN public.roles r ON r.id = m.role_id
        LEFT JOIN public.departments d ON d.hotel_id = m.hotel_id AND d.id = m.department_id
        WHERE m.is_active AND m.user_id = :subject AND (
            (r.code = 'HOTEL_MANAGER' AND m.department_id IS NULL)
            OR (r.code IN ('STAFF', 'DEPARTMENT_MANAGER', 'RECEPTIONIST')
                AND d.is_active AND d.deleted_at IS NULL)
        )
    ) choices ON choices.user_id = u.id
    WHERE u.id = :subject AND u.is_active AND u.deleted_at IS NULL
      AND public.auth_session_valid(:binding, :subject)
    ORDER BY choices.hotel_name, choices.hotel_id
""")


async def navigation(identity: _SessionIdentity) -> dict:
    subject = principal_id(identity)
    async with asyncio.timeout(5), sessions.begin() as session:
        rows = (await session.execute(_NAVIGATION, {
            "subject": subject, "binding": identity._session_id,
        })).all()
    if not rows:
        raise InvalidCredentials()
    return {
        "user_id": str(subject),
        "display_name": f"{rows[0].first_name} {rows[0].last_name}",
        "hotels": [
            {
                "hotel_id": str(row.hotel_id),
                "display_name": row.hotel_name,
                "role_code": row.role_code,
                "department_id": str(row.department_id) if row.department_id else None,
                "department_name": row.department_name,
            }
            for row in rows if row.hotel_id
        ],
    }
