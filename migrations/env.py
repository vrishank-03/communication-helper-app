# migrations/env.py
"""
Alembic migration environment for educator_eval_app.
Resolves DATABASE_URL from core.config (with optional programmatic or `-x db_url=...` override)
and binds core.schema.metadata for schema verification and autogeneration.
"""

from logging.config import fileConfig
from pathlib import Path
import sys

from alembic import context
from sqlalchemy import create_engine, pool

# Ensure repository root is importable regardless of working directory
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.config import DATABASE_URL
from core.schema import metadata

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = metadata


def _resolve_db_url() -> str:
    """Resolve SQLAlchemy database URL from `-x db_url=...`, config override, or core.config."""
    x_args = context.get_x_argument(as_dictionary=True)
    raw_url = (
        x_args.get("db_url")
        or config.get_main_option("sqlalchemy.url")
        or DATABASE_URL
    ).strip()

    if raw_url.startswith("postgres://"):
        raw_url = "postgresql+psycopg2://" + raw_url[len("postgres://"):]
    elif raw_url.startswith("postgresql://"):
        raw_url = "postgresql+psycopg2://" + raw_url[len("postgresql://"):]

    return raw_url


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode (emits SQL without opening a DB connection)."""
    url = _resolve_db_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode inside a transactional PostgreSQL connection."""
    connectable = create_engine(
        _resolve_db_url(),
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
