# services/review.py
"""
Admin review actions: decide escalated sessions, resolve security and conduct
holds, reopen failed sessions, and close educator reports.

Every action requires an authenticated `ACTIVE` reviewer admin context, runs in
one PostgreSQL transaction (`FOR UPDATE`), records the real admin name and ID in
`resolved_by` and `admin_review`, and appends an immutable `admin_audit_log` row
with `before_state`, `after_state`, and `reason`.
"""

from datetime import datetime, timezone
import json

from psycopg2.extras import RealDictCursor

from core.config import CONDUCT_FLAG_REASON, SECURITY_FLAG_REASON, logger
from core.database import get_conn
from core.models import safe_json
from services.admin_auth import PermissionDeniedError, require_role
from services.audit import record_admin_action
from services.jobs import get_active_job, infer_task_type

REVIEWER_ROLES = ("REVIEWER", "SENIOR_REVIEWER", "SUPERADMIN")

# action -> (phase the session must be in, resulting phase; None = resume the evaluation)
SESSION_ACTIONS = {
    "CERTIFIED":           ("ESCALATED", "CERTIFIED"),
    "NOT_CERTIFIED":       ("ESCALATED", "NOT_CERTIFIED"),
    "VIOLATION_CONFIRMED": ("ESCALATED_PLAGIARISM", "REJECTED"),
    "HOLD_CLEARED":        ("ESCALATED_PLAGIARISM", None),
    "CONDUCT_CONFIRMED":   ("ESCALATED_CONDUCT", "REJECTED"),
    "CONDUCT_CLEARED":     ("ESCALATED_CONDUCT", None),
    "REOPENED":            ("ERROR", None),
}

# Negative outcomes and conduct-hold resolutions must carry an explanation for the educator
NOTE_REQUIRED = {
    "NOT_CERTIFIED",
    "VIOLATION_CONFIRMED",
    "CONDUCT_CONFIRMED",
    "CONDUCT_CLEARED",
}


class ReviewError(Exception):
    """Raised when a review action cannot be applied."""


def _validate_reviewer_admin(admin: dict | None) -> tuple[str, str, str, str]:
    """
    Verify `admin` is an authenticated `ACTIVE` reviewer and return
    `(admin_id, admin_name, admin_email, resolved_by_label)`.
    Rejects missing, disabled, unauthorized, or generic `"admin"` identities.
    """
    try:
        verified = require_role(admin, *REVIEWER_ROLES)
    except PermissionDeniedError as exc:
        raise ReviewError(str(exc)) from exc

    admin_id = str(verified.get("id") or "").strip()
    admin_name = str(verified.get("name") or "").strip()
    admin_email = str(verified.get("email") or "").strip()

    if not admin_id or not admin_name or not admin_email:
        raise ReviewError("Authenticated administrator identity is incomplete.")
    if admin_name.lower() == "admin" and admin_id.lower() == "admin":
        raise ReviewError("Generic 'admin' identity is not permitted for review actions.")

    resolved_by = f"{admin_name} ({admin_id})"
    return admin_id, admin_name, admin_email, resolved_by


def _resume_phase(state_data: dict) -> str:
    return "FOLLOW_UP" if state_data.get("active_question") else "AWAITING_VIDEO"


def _pop_unprocessed_answer_marker(conversation: list) -> bool:
    """
    Remove a trailing unprocessed `{"type": "answer"}` marker from `conversation`
    (even if followed by a `conduct_flag` or `admin_review`), without touching
    already-evaluated rounds (`video_eval` / `answer_eval`).
    """
    for idx in range(len(conversation) - 1, -1, -1):
        entry = conversation[idx]
        if not isinstance(entry, dict):
            continue
        etype = entry.get("type")
        if etype == "answer":
            conversation.pop(idx)
            return True
        if etype in ("video_eval", "answer_eval", "round_decision", "question", "scenario"):
            return False
    return False


def resolve_session(
    session_id: str,
    action: str,
    note: str = "",
    admin: dict | None = None,
    *,
    ip: str | None = None,
) -> str:
    """
    Apply an authenticated admin decision to a session, attribute `resolved_by`
    and `admin_review`, and write an `admin_audit_log` row in the same transaction.
    """
    admin_id, admin_name, admin_email, resolved_by = _validate_reviewer_admin(admin)

    if action not in SESSION_ACTIONS:
        raise ReviewError(f"Unknown review action: {action}")

    note = (note or "").strip()
    if action in NOTE_REQUIRED and not note:
        raise ReviewError("Please add a note for the educator explaining this decision.")

    expected_phase, target_phase = SESSION_ACTIONS[action]

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT educator_id, phase, round_number, conversation, state_data "
                "FROM evaluation_sessions "
                "WHERE id = %s FOR UPDATE",
                (session_id,),
            )
            row = cur.fetchone()
            if not row or row["phase"] != expected_phase:
                raise ReviewError(
                    "This session has already been handled. Refresh to see its current status."
                )

            if get_active_job(session_id, conn=conn) is not None:
                raise ReviewError(
                    "A grading worker is currently processing this session. "
                    "Wait for the active worker lease to finish before resolving."
                )

            conversation = safe_json(row["conversation"], [])
            if not isinstance(conversation, list):
                conversation = []
            state_data = safe_json(row["state_data"], {})
            if not isinstance(state_data, dict):
                state_data = {}
            round_no = int(row.get("round_number") or 1)

            before_state = {
                "phase": row["phase"],
                "educator_id": row.get("educator_id"),
                "round_number": round_no,
            }

            if action in ("REOPENED", "CONDUCT_CLEARED"):
                cur.execute(
                    """
                    UPDATE processing_jobs
                    SET status = 'CANCELLED',
                        error_kind = 'admin_reopened',
                        error_detail = %s,
                        finished_at = CURRENT_TIMESTAMP,
                        lease_expires_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE session_id = %s
                      AND status = ANY(ARRAY['QUEUED'::text, 'RUNNING'::text])
                    """,
                    (f"Cancelled via admin action {action}", session_id),
                )

                task_type = infer_task_type(conversation, state_data, round_no)
                if _pop_unprocessed_answer_marker(conversation):
                    cur.execute(
                        "DELETE FROM submissions WHERE id IN ("
                        "SELECT id FROM submissions "
                        "WHERE session_id = %s AND task_type = %s "
                        "ORDER BY created_at DESC LIMIT 1)",
                        (session_id, task_type),
                    )

            new_phase = target_phase or _resume_phase(state_data)
            reviewed_at = datetime.now(timezone.utc).isoformat()
            conversation.append(
                {
                    "type": "admin_review",
                    "action": action,
                    "note": note,
                    "reviewed_at": reviewed_at,
                    "reviewer_id": admin_id,
                    "reviewer_name": admin_name,
                    "reviewer_email": admin_email,
                    "resolved_by": resolved_by,
                }
            )

            cur.execute(
                "UPDATE evaluation_sessions "
                "SET phase = %s, conversation = %s::jsonb, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = %s",
                (new_phase, json.dumps(conversation, default=str), session_id),
            )

            resolved_flags = 0
            if expected_phase == "ESCALATED_PLAGIARISM":
                cur.execute(
                    "UPDATE evaluation_flags "
                    "SET status = 'RESOLVED', resolution_note = %s, resolution_action = %s, "
                    "    resolved_by = %s, resolved_at = CURRENT_TIMESTAMP "
                    "WHERE session_id = %s AND reason = %s AND status = 'OPEN'",
                    (
                        note or action.replace("_", " ").capitalize(),
                        action,
                        resolved_by,
                        session_id,
                        SECURITY_FLAG_REASON,
                    ),
                )
                resolved_flags = cur.rowcount
            elif expected_phase == "ESCALATED_CONDUCT":
                cur.execute(
                    "UPDATE evaluation_flags "
                    "SET status = 'RESOLVED', resolution_note = %s, resolution_action = %s, "
                    "    resolved_by = %s, resolved_at = CURRENT_TIMESTAMP "
                    "WHERE session_id = %s AND reason = %s AND status = 'OPEN'",
                    (
                        note,
                        action,
                        resolved_by,
                        session_id,
                        CONDUCT_FLAG_REASON,
                    ),
                )
                resolved_flags = cur.rowcount

            after_state = {
                "phase": new_phase,
                "action": action,
                "resolved_by": resolved_by,
                "resolved_flags": resolved_flags,
            }

            record_admin_action(
                action=f"SESSION_{action}",
                admin_id=admin_id,
                admin_email=admin_email,
                target_type="evaluation_session",
                target_id=session_id,
                before_state=before_state,
                after_state=after_state,
                reason=note or f"Applied {action}",
                ip=ip,
                cur=cur,
            )
        conn.commit()

    logger.info(
        f"services.review - Session {session_id}: {action} -> {new_phase} by {admin_email}"
    )
    return new_phase


def resolve_report(
    flag_id: str,
    note: str = "",
    admin: dict | None = None,
    *,
    ip: str | None = None,
) -> None:
    """
    Close an educator dispute/report with real `resolved_by` attribution and an
    atomic `admin_audit_log` entry in the same transaction.
    """
    admin_id, admin_name, admin_email, resolved_by = _validate_reviewer_admin(admin)
    clean_note = (note or "").strip() or None

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT id, session_id, educator_id, reason, status, resolution_note, resolved_by
                FROM evaluation_flags
                WHERE id = %s
                FOR UPDATE
                """,
                (flag_id,),
            )
            existing = cur.fetchone()
            if not existing or existing["status"] != "OPEN":
                raise ReviewError("This report has already been resolved.")

            before_state = {
                "status": existing["status"],
                "session_id": existing["session_id"],
                "educator_id": existing["educator_id"],
                "reason": existing["reason"],
                "resolution_note": existing["resolution_note"],
                "resolved_by": existing["resolved_by"],
            }

            cur.execute(
                """
                UPDATE evaluation_flags
                SET status = 'RESOLVED',
                    resolution_note = %s,
                    resolution_action = 'REPORT_RESOLVED',
                    resolved_by = %s,
                    resolved_at = CURRENT_TIMESTAMP
                WHERE id = %s AND status = 'OPEN'
                """,
                (clean_note, resolved_by, flag_id),
            )
            if cur.rowcount != 1:
                raise ReviewError("This report has already been resolved.")

            after_state = {
                "status": "RESOLVED",
                "session_id": existing["session_id"],
                "educator_id": existing["educator_id"],
                "resolution_action": "REPORT_RESOLVED",
                "resolution_note": clean_note,
                "resolved_by": resolved_by,
            }

            record_admin_action(
                action="DISPUTE_RESOLVED",
                admin_id=admin_id,
                admin_email=admin_email,
                target_type="evaluation_flag",
                target_id=flag_id,
                before_state=before_state,
                after_state=after_state,
                reason=clean_note or f"Resolved educator report ({existing['reason']})",
                ip=ip,
                cur=cur,
            )
        conn.commit()

    logger.info(f"services.review - Report {flag_id} resolved by {admin_email}")
