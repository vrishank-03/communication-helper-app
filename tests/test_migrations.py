# tests/test_migrations.py
"""
Phase 0.1 automated tests:
- Alembic configuration & baseline revision integrity
- Fail-fast startup schema revision check (missing table, empty table, mismatch, match, caching)
- Absence of legacy runtime `init_db()` DDL from Streamlit reruns
"""

from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

from psycopg2 import errors as pg_errors

from core import database
from core.database import (
    SchemaVersionError,
    get_current_db_revisions,
    get_expected_revision,
    reset_schema_check_cache,
    verify_db_schema,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


class _FakeCursor:
    def __init__(self, rows=None, exc=None):
        self._rows = rows or []
        self._exc = exc
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql):
        self.queries.append(sql)
        if self._exc is not None:
            raise self._exc

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    def __init__(self, rows=None, exc=None):
        self.cursor_obj = _FakeCursor(rows=rows, exc=exc)
        self.rolled_back = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def cursor(self):
        return self.cursor_obj

    def rollback(self):
        self.rolled_back = True


class TestPhase01Migrations(unittest.TestCase):
    def setUp(self):
        reset_schema_check_cache()
        get_expected_revision.cache_clear()

    def tearDown(self):
        reset_schema_check_cache()
        get_expected_revision.cache_clear()

    def test_expected_head_is_single_baseline_revision(self):
        self.assertEqual(get_expected_revision(), "0005_media_objects_and_storage")

    def test_init_db_removed_from_database_and_app(self):
        self.assertFalse(
            hasattr(database, "init_db"),
            "init_db() must be removed from core.database so DDL never runs at runtime.",
        )
        app_source = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
        self.assertNotIn("init_db", app_source)
        self.assertIn("verify_db_schema()", app_source)

    def test_missing_alembic_version_table_rolls_back_and_fails_fast(self):
        conn = _FakeConn(exc=pg_errors.UndefinedTable("relation \"alembic_version\" does not exist"))
        self.assertIsNone(get_current_db_revisions(conn=conn))
        self.assertTrue(conn.rolled_back)

        conn2 = _FakeConn(exc=pg_errors.UndefinedTable("relation \"alembic_version\" does not exist"))
        with self.assertRaises(SchemaVersionError) as ctx:
            verify_db_schema(conn=conn2)

        self.assertIn("alembic_version", str(ctx.exception))
        self.assertIn("0005_media_objects_and_storage", str(ctx.exception))
        self.assertIn("alembic upgrade head", str(ctx.exception))
        self.assertIsNone(ctx.exception.current_revisions)
        self.assertEqual(ctx.exception.expected_revision, "0005_media_objects_and_storage")

    def test_empty_alembic_version_table_fails_fast(self):
        conn = _FakeConn(rows=[])
        with self.assertRaises(SchemaVersionError) as ctx:
            verify_db_schema(conn=conn)

        self.assertIn("empty", str(ctx.exception))
        self.assertEqual(ctx.exception.current_revisions, ())

    def test_mismatched_revision_fails_fast_with_clear_versions(self):
        conn = _FakeConn(rows=[("0000_legacy_rev",)])
        with self.assertRaises(SchemaVersionError) as ctx:
            verify_db_schema(conn=conn)

        msg = str(ctx.exception)
        self.assertIn("0000_legacy_rev", msg)
        self.assertIn("0005_media_objects_and_storage", msg)
        self.assertIn("alembic upgrade head", msg)
        self.assertEqual(ctx.exception.current_revisions, ("0000_legacy_rev",))
        self.assertEqual(ctx.exception.expected_revision, "0005_media_objects_and_storage")

    def test_matching_revision_caches_across_reruns_and_failures_do_not_cache(self):
        bad_conn = _FakeConn(rows=[("0000_stale",)])
        good_conn = _FakeConn(rows=[("0005_media_objects_and_storage",)])

        with patch.object(database, "get_conn", side_effect=[bad_conn, good_conn]) as mocked_get_conn:
            # 1. Startup fails on stale DB -> must NOT cache failure
            with self.assertRaises(SchemaVersionError):
                verify_db_schema()
            self.assertEqual(mocked_get_conn.call_count, 1)

            # 2. Next request after migration succeeds -> queries DB and caches result
            rev = verify_db_schema()
            self.assertEqual(rev, "0005_media_objects_and_storage")
            self.assertEqual(mocked_get_conn.call_count, 2)

            # 3. Subsequent Streamlit rerun -> zero DB connections opened
            rev_cached = verify_db_schema()
            self.assertEqual(rev_cached, "0005_media_objects_and_storage")
            self.assertEqual(mocked_get_conn.call_count, 2)

    def test_offline_sql_generation_succeeds(self):
        proc = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("CREATE TABLE educators", proc.stdout)
        self.assertIn("CREATE TABLE evaluation_sessions", proc.stdout)
        self.assertIn("CREATE TABLE submissions", proc.stdout)
        self.assertIn("CREATE TABLE evaluation_flags", proc.stdout)
        self.assertIn("CREATE TABLE processing_events", proc.stdout)
        self.assertIn("CREATE TABLE admin_audit_log", proc.stdout)
        self.assertIn("CREATE TABLE admin_claims", proc.stdout)
        self.assertIn("CREATE TABLE processing_jobs", proc.stdout)
        self.assertIn("CREATE TABLE admins", proc.stdout)
        self.assertIn("CREATE TABLE auth_sessions", proc.stdout)
        self.assertIn("CREATE TABLE cohorts", proc.stdout)
        self.assertIn("CREATE TABLE sso_consumed_tokens", proc.stdout)
        self.assertIn("CREATE TABLE media_objects", proc.stdout)
        self.assertIn("INSERT INTO alembic_version", proc.stdout)

    def test_live_database_matches_alembic_head_and_check(self):
        rev = verify_db_schema(force=True)
        self.assertEqual(rev, "0005_media_objects_and_storage")

        proc = subprocess.run(
            [sys.executable, "-m", "alembic", "check"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
