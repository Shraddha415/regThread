"""Alembic environment.

The §3 DDL is the source of truth (§13.3 item 2), so migrations are hand-written `op.execute()` blocks
and `--autogenerate` is not part of the workflow. `target_metadata` is still wired up so that
`alembic check` can report drift between `db/models.py` and the live schema.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from regthreads.settings import get_settings

config = context.config

# disable_existing_loggers=False: running migrations in-process (tests) must not silence the app loggers.
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# settings.py is the only reader of the environment. `%` must be escaped because Alembic passes this
# value through configparser, which treats it as interpolation syntax.
config.set_main_option("sqlalchemy.url", get_settings().database_url.replace("%", "%%"))

try:
    from regthreads.db.models import Base

    target_metadata = Base.metadata
except ImportError:  # models.py arrives in the next commit; migrations must not depend on it
    target_metadata = None


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of executing it (`alembic upgrade head --sql`)."""
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
