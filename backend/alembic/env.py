from alembic import context
from sqlalchemy import create_engine

from app import models  # Register every application table before Alembic reads metadata.
from app.database import Base, database_url


def run_migrations():
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    context.configure(url=database_url, target_metadata=Base.metadata, literal_binds=True)
    run_migrations()
else:
    with create_engine(database_url, connect_args={"connect_timeout": 5}).connect() as connection:
        context.configure(connection=connection, target_metadata=Base.metadata)
        run_migrations()
