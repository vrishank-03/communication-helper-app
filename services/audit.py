# services/audit.py
"""
Append-only administrative audit log service (Phase 0.3A).

Intentionally exposes ONLY `record_admin_action` and `list_audit_logs`
(no update or delete helpers), backed by a PostgreSQL BEFORE UPDATE OR DELETE trigger
on `admin_audit_log`.
"""

import json
from typing import Any

from psycopg2.extras import RealDictCursor

from core.config import logger
from core.database import get_conn
from core.models import safe_json

__all__ = ["record_admin_action", "list_audit_logs", "list_distinct_audit_actions"]

_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "password_hash",
        "new_password",
        "old_password",
        "token",
        "raw_token",
        "session_token",
        "token_hash",
        "secret",
        "api_key",
    }
)


def _scrub_sensitive(payload: Any) -> Any:
    """Recursively redact sensitive credential keys before persisting JSON audit state."""
    if payload is None:
        return None
    if isinstance(payload, dict):
        return {
            str(k): (
                "[REDACTED]"
                if str(k).strip().lower() in _SENSITIVE_KEYS
                else _scrub_sensitive(v)
            )
            for k, v in payload.items()
        }
    if isinstance(payload, (list, tuple)):
        return [_scrub_sensitive(item) for item in payload]
    return payload


def _to_json_param(payload: Any) -> str | None:
    if payload is None:
        return None
    scrubbed = _scrub_sensitive(payload)
    return json.dumps(scrubbed, default=str)


def _format_audit_row(row: dict) -> dict:
    out = dict(row)
    if out.get("before_state") is not None:
        out["before_state"] = safe_json(out["before_state"], out["before_state"])
    if out.get("after_state") is not None:
        out["after_state"] = safe_json(out["after_state"], out["after_state"])
    return out


def record_admin_action(
    *,
    action: str,
    admin_id: str | None = None,
    admin_email: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    before_state: dict | list | None = None,
    after_state: dict | list | None = None,
    reason: str | None = None,
    ip: str | None = None,
    cur=None,
) -> dict:
    """
    Append an immutable audit log record to `admin_audit_log`.

    If `cur` is supplied, executes inside the caller's open DB transaction so the
    domain mutation and audit row commit atomically together.
    """
    clean_action = (action or "").strip()
    if not clean_action:
        raise ValueError("Audit `action` must be a non-empty string.")

    clean_email = (admin_email or "").strip() or None
    clean_target_type = (target_type or "").strip() or None
    clean_target_id = str(target_id).strip() if target_id is not None and str(target_id).strip() else None
    clean_reason = (reason or "").strip() or None
    clean_ip = (ip or "").strip() or None

    before_json = _to_json_param(before_state)
    after_json = _to_json_param(after_state)

    insert_sql = """
        INSERT INTO admin_audit_log (
            admin_id, admin_email, action, target_type, target_id,
            before_state, after_state, reason, ip
        )
        VALUES (
            %s, %s, %s, %s, %s,
            %s::jsonb, %s::jsonb, %s, %s
        )
        RETURNING id, admin_id, admin_email, action, target_type, target_id,
                  before_state, after_state, reason, ip, created_at
    """
    params = (
        admin_id,
        clean_email,
        clean_action,
        clean_target_type,
        clean_target_id,
        before_json,
        after_json,
        clean_reason,
        clean_ip,
    )

    if cur is not None:
        cur.execute(insert_sql, params)
        fetched = cur.fetchone()
        if isinstance(fetched, dict):
            return _format_audit_row(fetched)
        cols = [desc[0] for desc in cur.description]
        return _format_audit_row(dict(zip(cols, fetched)))

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as managed_cur:
            managed_cur.execute(insert_sql, params)
            row = managed_cur.fetchone()
        conn.commit()

    logger.info(
        f"services.audit - Recorded action='{clean_action}' actor='{clean_email or admin_id or 'system'}' "
        f"target='{clean_target_type}:{clean_target_id}'"
    )
    return _format_audit_row(row)


def list_audit_logs(
    limit: int = 100,
    action_filter: str | None = None,
    admin_filter: str | None = None,
) -> list[dict]:
    """
    Query append-only audit rows newest-first, with optional action and admin filters.
    """
    if limit is None or int(limit) <= 0:
        raise ValueError("`limit` must be a positive integer.")
    bounded_limit = min(int(limit), 1000)

    clauses: list[str] = []
    params: list[Any] = []

    if action_filter and action_filter.strip():
        clauses.append("UPPER(l.action) = UPPER(%s)")
        params.append(action_filter.strip())

    if admin_filter and admin_filter.strip():
        needle = admin_filter.strip()
        like_needle = f"%{needle}%"
        clauses.append(
            "(COALESCE(l.admin_id::text, '') = %s "
            "OR COALESCE(l.admin_email, '') ILIKE %s "
            "OR COALESCE(a.name, '') ILIKE %s)"
        )
        params.extend([needle, like_needle, like_needle])

    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    params.append(bounded_limit)

    query = f"""
        SELECT l.id,
               l.admin_id,
               l.admin_email,
               a.name AS admin_name,
               l.action,
               l.target_type,
               l.target_id,
               l.before_state,
               l.after_state,
               l.reason,
               l.ip,
               l.created_at
        FROM admin_audit_log l
        LEFT JOIN admins a ON a.id = l.admin_id
        {where_sql}
        ORDER BY l.created_at DESC, l.id DESC
        LIMIT %s
    """

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, tuple(params))
            rows = cur.fetchall()

    return [_format_audit_row(r) for r in rows]


def list_distinct_audit_actions() -> list[str]:
    """Return all distinct `action` names currently recorded in `admin_audit_log`, sorted A-Z."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT action FROM admin_audit_log ORDER BY action ASC")
            rows = cur.fetchall()
    return [str(r[0]) for r in rows if r and r[0]]
