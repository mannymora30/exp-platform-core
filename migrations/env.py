from alembic import context
from sqlalchemy import Connection

from exp_platform.config import database


def migrate(connection: Connection) -> None:
    context.configure(connection=connection, transactional_ddl=True)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    raise RuntimeError("Use an online PostgreSQL connection")
provided = context.config.attributes.get("connection")
if provided is not None:
    migrate(provided)
else:
    engine = database()
    try:
        with engine.connect() as connection:
            migrate(connection)
    finally:
        engine.dispose()
