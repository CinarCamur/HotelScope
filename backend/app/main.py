import asyncio
from contextlib import asynccontextmanager
from typing import Literal

from fastapi import FastAPI, Response, status
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from .authentication.http import AuthenticationResponses, authentication, router
from .business.sessions import business_engine
from .database import database_url

# Limit the probe independently of Alembic and business queries.
HEALTH_QUERY = text("SELECT 1")
HEALTH_TIMEOUT = 4
engine = create_async_engine(
    database_url,
    pool_pre_ping=True,
    pool_timeout=0.5,
    connect_args={"connect_timeout": 2, "options": "-c statement_timeout=1000"},
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        async with authentication(app):
            yield
    finally:
        await engine.dispose()
        await business_engine.dispose()


app = FastAPI(title="HotelScope", lifespan=lifespan)
app.add_middleware(AuthenticationResponses)
app.include_router(router)


class Health(BaseModel):
    backend: Literal["ok"] = "ok"
    database: Literal["ok", "unavailable"]


@app.get("/health", responses={503: {"model": Health}})
async def health(response: Response) -> Health:
    response.headers["Cache-Control"] = "no-store"
    try:
        async with asyncio.timeout(HEALTH_TIMEOUT):
            async with engine.connect() as connection:
                await connection.execute(HEALTH_QUERY)
    except (SQLAlchemyError, TimeoutError):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return Health(database="unavailable")
    return Health(database="ok")
