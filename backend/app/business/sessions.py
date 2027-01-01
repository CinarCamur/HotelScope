"""One business transaction per attempt. Helpers never commit or close the session."""

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.database import database_url

from . import actors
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


@asynccontextmanager
async def write_transaction(identity: actors.IdentityProvider):
    """Bind only this attempt. Check again after implicit flush and uniqueness waits."""
    async with sessions.begin() as session:
        session.info[actors.WRITER] = identity
        yield session
        await session.flush()
        await actors.authenticated_user_id(session, identity)


async def run_write[T](
    operation: Callable[[AsyncSession], Awaitable[T]], *, identity: actors.IdentityProvider | None = None,
) -> T:
    """Retry only transactions PostgreSQL reports as aborted, including at commit."""
    for _ in range(3):
        try:
            transaction = sessions.begin() if identity is None else write_transaction(identity)
            async with transaction as session:
                result = await operation(session)
            return result
        except DBAPIError as error:
            if getattr(error.orig, "sqlstate", None) not in ("40P01", "40001"):
                break
    # Raise outside the handler so __context__ cannot retain SQL parameters.
    raise BusinessError("Update failed")
