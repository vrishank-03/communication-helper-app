# services/review.py
"""
Admin review actions: decide escalated sessions, resolve security and conduct
holds, reopen failed sessions, and close educator reports.

Each action runs in one transaction, locks the session row (`FOR UPDATE`),
checks for active worker leases, and verifies the expected phase so the same
item can never be resolved twice or overwritten mid-flight.
"""

import json
from datetime import datetime, timezone

from psycopg2.extras import RealDictCursor

from core.config import CONDUCT_FLAG_REASON, SECURITY_FLAG_REASON, logger
from core.database import get_conn
from core.models import safe_json
from services.jobs import get_active_job, infer_task_type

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


def resolve_session(session_id: str, action: str, note: str = "") -> str:
    """Apply an admin decision to a session and return its new phase."""
    if action not in SESSION_ACTIONS:
        raise ReviewError(f"Unknown review action: {action}")

    note = (note or "").strip()
    if action in NOTE_REQUIRED and not note:
        raise ReviewError("Please add a note for the educator explaining this decision.")

    expected_phase, target_phase = SESSION_ACTIONS[action]

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT phase, round_number, conversation, state_data "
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

            if action in ("REOPENED", "CONDUCT_CLEARED"):
                # Cancel any stale non-terminal job rows for this session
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

                # Drop the unprocessed video marker and its hash so the educator can resubmit cleanly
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
            conversation.append(
                {
                    "type": "admin_review",
                    "action": action,
                    "note": note,
                    "reviewed_at": datetime.now(timezone.utc).isoformat(),
                }
            )

            cur.execute(
                "UPDATE evaluation_sessions "
                "SET phase = %s, conversation = %s::jsonb, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = %s",
                (new_phase, json.dumps(conversation, default=str), session_id),
            )

            if expected_phase == "ESCALATED_PLAGIARISM":
                cur.execute(
                    "UPDATE evaluation_flags "
                    "SET status = 'RESOLVED', resolution_note = %s, resolution_action = %s, "
                    "    resolved_at = CURRENT_TIMESTAMP "
                    "WHERE session_id = %s AND reason = %s AND status = 'OPEN'",
                    (
                        note or action.replace("_", " ").capitalize(),
                        action,
                        session_id,
                        SECURITY_FLAG_REASON,
                    ),
                )
            elif expected_phase == "ESCALATED_CONDUCT":
                cur.execute(
                    "UPDATE evaluation_flags "
                    "SET status = 'RESOLVED', resolution_note = %s, resolution_action = %s, "
                    "    resolved_at = CURRENT_TIMESTAMP "
                    "WHERE session_id = %s AND reason = %s AND status = 'OPEN'",
                    (
                        note,
                        action,
                        session_id,
                        CONDUCT_FLAG_REASON,
                    ),
                )
        conn.commit()

    logger.info(f"services.review - Session {session_id}: {action} -> {new_phase}")
    return new_phase


def resolve_report(flag_id: str, note: str = "") -> None:
    """Close an educator report with an optional note shown to the educator."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE evaluation_flags "
                "SET status = 'RESOLVED', resolution_note = %s, resolved_at = CURRENT_TIMESTAMP "
                "WHERE id = %s AND status = 'OPEN'",
                ((note or "").strip() or None, flag_id),
            )
            if cur.rowcount != 1:
                raise ReviewError("This report has already been resolved.")
        conn.commit()
    logger.info(f"services.review - Report {flag_id} resolved")
