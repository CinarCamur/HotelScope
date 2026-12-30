"""Public operations use sessions.begin(). Helpers never commit or close the session."""

from collections.abc import Awaitable, Callable

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import database_url

from .errors import BusinessError

if database_url.username != "hotelscope_app":
    raise RuntimeError("Business operations require the restricted application role")

business_engine = create_async_engine(
    database_url,
    isolation_level="READ COMMITTED",
    pool_pre_ping=True,
    hide_parameters=True,
)
sessions = async_sessionmaker(business_engine, autobegin=False)


async def run_write[T](operation: Callable[[AsyncSession], Awaitable[T]]) -> T:
    """Retry only transactions PostgreSQL reports as aborted, including at commit."""
    for attempt in range(3):
        try:
            async with sessions.begin() as session:
                result = await operation(session)
            return result
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) not in ("40P01", "40001") or attempt == 2:
                raise BusinessError("Update failed") from None
