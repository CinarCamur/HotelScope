"""Public operations use sessions.begin(). Helpers never commit or close the session."""

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import database_url

if database_url.username != "hotelscope_app":
    raise RuntimeError("Business operations require the restricted application role")

business_engine = create_async_engine(
    database_url,
    isolation_level="READ COMMITTED",
    pool_pre_ping=True,
    hide_parameters=True,
)
sessions = async_sessionmaker(business_engine, autobegin=False)
