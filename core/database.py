# core/database.py
"""
PostgreSQL connection management and fail-fast Alembic schema revision verification.

Schema DDL is managed exclusively via Alembic migrations (`alembic upgrade head`),
never executed dynamically during Streamlit page reruns.
"""

from functools import lru_cache

from alembic.config import Config
from alembic.script import ScriptDirectory
import psycopg2
from psycopg2 import errors as pg_errors

from core.config import BASE_DIR, DATABASE_URL, logger

ALEMBIC_INI_PATH = BASE_DIR / "alembic.ini"

# Cached once per Python process after a successful startup verification so
# Streamlit widget reruns incur zero schema queries and zero DDL table locks.
_verified_revision: str | None = None


class SchemaVersionError(RuntimeError):
    """Raised when the PostgreSQL database migration revision does not match codebase head."""

    def __init__(
        self,
        message: str,
        *,
        expected_revision: str | None = None,
        current_revisions: tuple[str, ...] | None = None,
    ):
        super().__init__(message)
        self.expected_revision = expected_revision
        self.current_revisions = current_revisions


def get_conn():
    """Return a fresh psycopg2 connection. Callers must close or use `with`."""
    try:
        return psycopg2.connect(DATABASE_URL)
    except Exception as e:
        logger.critical(f"core.database - Database connection failed: {e}")
        raise


@lru_cache(maxsize=1)
def get_expected_revision() -> str:
    """Return the single expected Alembic head revision configured in this repository."""
    if not ALEMBIC_INI_PATH.exists():
        raise SchemaVersionError(
            f"Alembic configuration file missing at '{ALEMBIC_INI_PATH}'."
        )

    alembic_cfg = Config(str(ALEMBIC_INI_PATH))
    script_dir = ScriptDirectory.from_config(alembic_cfg)
    heads = script_dir.get_heads()

    if len(heads) != 1:
        raise SchemaVersionError(
            f"Expected exactly 1 Alembic head revision in codebase, found {len(heads)}: {heads}."
        )
    return heads[0]


def get_current_db_revisions(conn=None) -> tuple[str, ...] | None:
    """
    Query `alembic_version` and return a sorted tuple of applied revision IDs,
    or `None` if the `alembic_version` table does not exist yet.
    """
    def _query(active_conn) -> tuple[str, ...] | None:
        try:
            with active_conn.cursor() as cur:
                cur.execute("SELECT version_num FROM alembic_version")
                rows = cur.fetchall()
            return tuple(sorted(str(r[0]) for r in rows if r and r[0]))
        except pg_errors.UndefinedTable:
            active_conn.rollback()
            return None

    if conn is not None:
        return _query(conn)

    with get_conn() as managed_conn:
        return _query(managed_conn)


def reset_schema_check_cache() -> None:
    """Clear the in-process schema verification cache (used by tests and CLI tools)."""
    global _verified_revision
    _verified_revision = None


def verify_db_schema(*, force: bool = False, conn=None) -> str:
    """
    Verify that the PostgreSQL database's Alembic revision matches codebase head.

    Caches a successful check per process so Streamlit reruns perform zero DB round-trips,
    while never caching failures so fixing migrations unblocks startup immediately.
    """
    global _verified_revision

    expected = get_expected_revision()
    if not force and conn is None and _verified_revision == expected:
        return expected

    current = get_current_db_revisions(conn=conn)

    if current is None:
        msg = (
            f"Database migration table 'alembic_version' is missing "
            f"(application expects revision '{expected}'). "
            f"Run 'alembic upgrade head' for a new database, or "
            f"'alembic stamp head' for an existing pre-Alembic database."
        )
        logger.critical(f"core.database - {msg}")
        raise SchemaVersionError(
            msg,
            expected_revision=expected,
            current_revisions=None,
        )

    if len(current) == 0:
        msg = (
            f"Database has no applied Alembic revision ('alembic_version' is empty), "
            f"but application expects '{expected}'. Run 'alembic upgrade head'."
        )
        logger.critical(f"core.database - {msg}")
        raise SchemaVersionError(
            msg,
            expected_revision=expected,
            current_revisions=current,
        )

    if current != (expected,):
        actual_str = ", ".join(current)
        msg = (
            f"Database schema revision mismatch: database is at '{actual_str}', "
            f"but application expects '{expected}'. "
            f"Run 'alembic upgrade head' before starting the application."
        )
        logger.critical(f"core.database - {msg}")
        raise SchemaVersionError(
            msg,
            expected_revision=expected,
            current_revisions=current,
        )

    if conn is None:
        _verified_revision = expected

    logger.info(f"core.database - Verified database schema revision: {expected}")
    return expected
