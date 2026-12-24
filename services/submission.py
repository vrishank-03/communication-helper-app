# services/submission.py
"""
Video submission: SHA-256 dedup + database registration + leased job creation + safe rollback.
"""

import hashlib
import json
import os
import tempfile
import uuid

from psycopg2.extras import RealDictCursor

from core.config import SECURITY_FLAG_REASON, logger
from core.database import get_conn
from core.models import safe_json
from services.jobs import (
    ActiveJobLeaseError,
    create_queued_job_in_tx,
    get_active_job,
    infer_task_type,
)


def submit_video(
    uploaded_file,
    session_id: str,
    educator_id: str,
    task_type: str,
    conversation: list,
    *,
    return_job: bool = False,
):
    """
    Register a video submission, atomically acquire a `QUEUED` processing job lease,
    and return `tmp_path` (or `(tmp_path, job_id)` when `return_job=True`).
    """
    if not session_id or not educator_id:
        logger.error("services.submission - Invalid session or unauthenticated user.")
        raise RuntimeError("Invalid session or unauthenticated user.")

    logger.debug(f"services.submission - Processing video for session {session_id}")
    file_bytes = uploaded_file.getvalue()
    file_hash = hashlib.sha256(file_bytes).hexdigest()

    extension = os.path.splitext(uploaded_file.name or "")[1].lower()
    if extension not in {".mp4", ".mov", ".webm"}:
        extension = ".mp4"

    tmp_path = None
    job_id = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=extension) as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name

        with get_conn() as conn:
            try:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    # Lock session row to serialize concurrent submissions
                    cur.execute(
                        "SELECT phase, round_number, conversation, state_data "
                        "FROM evaluation_sessions WHERE id = %s FOR UPDATE",
                        (session_id,),
                    )
                    srow = cur.fetchone()
                    if not srow:
                        raise RuntimeError(f"Session {session_id} not found.")

                    if get_active_job(session_id, conn=conn) is not None:
                        raise ActiveJobLeaseError(
                            "Your video is already being processed. Please wait for the current evaluation to finish."
                        )

                    round_no = int(srow.get("round_number") or 1)
                    sd = safe_json(srow.get("state_data"), {})
                    if not isinstance(sd, dict):
                        sd = {}
                    q_index = int(sd.get("active_q_index", 0) or 0)

                    # ── FORENSICS: Duplicate check ──────────────────────────────
                    cur.execute(
                        "SELECT id, session_id, educator_id FROM submissions "
                        "WHERE file_sha256 = %s LIMIT 1",
                        (file_hash,),
                    )
                    existing = cur.fetchone()

                    if existing:
                        orig_ed = existing.get("educator_id")
                        if orig_ed == educator_id:
                            # Branch A: Honest Mistake
                            logger.warning(
                                f"services.submission - Honest duplicate by {educator_id}"
                            )
                            raise ValueError(
                                "It looks like you just uploaded the exact same video file again. "
                                "Please record a fresh response for this question!"
                            )
                        else:
                            # Branch B: Genuine Cheating / Plagiarism
                            logger.critical(
                                f"services.submission - PLAGIARISM: {educator_id} copied {orig_ed}"
                            )

                            cur.execute(
                                "INSERT INTO evaluation_flags "
                                "(id, session_id, educator_id, reason, details) "
                                "VALUES (%s, %s, %s, %s, %s)",
                                (
                                    str(uuid.uuid4()),
                                    session_id,
                                    educator_id,
                                    SECURITY_FLAG_REASON,
                                    f"Video hash matches file originally submitted by Educator {orig_ed} in session {existing['session_id']}",
                                ),
                            )
                            cur.execute(
                                "UPDATE evaluation_sessions SET phase = 'ESCALATED_PLAGIARISM', "
                                "updated_at = CURRENT_TIMESTAMP WHERE id = %s",
                                (session_id,),
                            )
                            conn.commit()
                            raise ValueError(
                                "This video matches a submission from another educator. "
                                "Your session has been placed on hold for review by a Master Trainer."
                            )

                    # ── Register valid submission + leased QUEUED job ───────────
                    cur.execute(
                        "INSERT INTO submissions "
                        "(id, session_id, educator_id, file_sha256, task_type) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (
                            str(uuid.uuid4()),
                            session_id,
                            educator_id,
                            file_hash,
                            task_type,
                        ),
                    )

                    job = create_queued_job_in_tx(
                        cur,
                        session_id=session_id,
                        task_type=task_type,
                        round_number=round_no,
                        question_index=q_index,
                        idempotency_seed=file_hash,
                    )
                    job_id = job["id"]

                    # Append answer marker to conversation & move phase
                    conversation.append({"type": "answer", "content": "[Video queued]"})

                    cur.execute(
                        "UPDATE evaluation_sessions "
                        "SET phase = 'PROCESSING_VIDEO', "
                        "    conversation = %s::jsonb, "
                        "    updated_at = CURRENT_TIMESTAMP "
                        "WHERE id = %s",
                        (json.dumps(conversation), session_id),
                    )
                conn.commit()
                logger.info(
                    f"services.submission - Registered video {file_hash[:12]} with job {job_id[:8]}"
                )
            except Exception as e:
                conn.rollback()
                logger.error(f"services.submission - DB transaction failed: {e}")
                raise

        return (tmp_path, job_id) if return_job else tmp_path

    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)
            logger.debug(f"services.submission - Cleaned up temp file {tmp_path}")
        raise


def revert_submission(session_id: str, *, cancel_job_id: str | None = None):
    """
    Rollback the database state if Celery fails to accept the task or after a worker lease expires.
    Refuses to reset when an active worker lease is running (unless cancelling a failed dispatch).
    """
    logger.warning(
        f"services.submission - Reverting submission for session {session_id}"
    )
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT phase, round_number, conversation, state_data "
                "FROM evaluation_sessions WHERE id = %s FOR UPDATE",
                (session_id,),
            )
            row = cur.fetchone()
            if not row:
                return

            if cancel_job_id:
                cur.execute(
                    """
                    UPDATE processing_jobs
                    SET status = 'CANCELLED',
                        error_kind = 'dispatch_failed',
                        error_detail = 'Broker dispatch failed; submission reverted',
                        finished_at = CURRENT_TIMESTAMP,
                        lease_expires_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s AND status = 'QUEUED'
                    """,
                    (cancel_job_id,),
                )
            else:
                active = get_active_job(session_id, conn=conn)
                if active is not None:
                    raise ActiveJobLeaseError(
                        "Cannot reset this submission while an evaluation worker holds an active lease."
                    )

                cur.execute(
                    """
                    UPDATE processing_jobs
                    SET status = 'CANCELLED',
                        error_kind = 'educator_reset',
                        error_detail = 'Educator reset submission after lease expiry or error',
                        finished_at = CURRENT_TIMESTAMP,
                        lease_expires_at = CURRENT_TIMESTAMP,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE session_id = %s
                      AND status = ANY(ARRAY['QUEUED'::text, 'RUNNING'::text])
                    """,
                    (session_id,),
                )

            conv = safe_json(row.get("conversation"), [])
            if not isinstance(conv, list):
                conv = []
            sd = safe_json(row.get("state_data"), {})
            if not isinstance(sd, dict):
                sd = {}
            round_no = int(row.get("round_number") or 1)
            task_type = infer_task_type(conv, sd, round_no)

            # Pop the trailing "[Video queued]" marker if unprocessed
            popped_answer = False
            if conv and isinstance(conv[-1], dict) and conv[-1].get("type") == "answer":
                conv.pop()
                popped_answer = True

            phase = "FOLLOW_UP" if sd.get("active_question") else "AWAITING_VIDEO"
            if phase == "AWAITING_VIDEO":
                for entry in reversed(conv):
                    if isinstance(entry, dict) and entry.get("type") == "question":
                        phase = "FOLLOW_UP"
                        break

            cur.execute(
                "UPDATE evaluation_sessions "
                "SET phase = %s, conversation = %s::jsonb, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = %s",
                (phase, json.dumps(conv), session_id),
            )

            if popped_answer or row.get("phase") == "ERROR":
                cur.execute(
                    "DELETE FROM submissions WHERE id IN ("
                    "SELECT id FROM submissions "
                    "WHERE session_id = %s AND task_type = %s "
                    "ORDER BY created_at DESC LIMIT 1"
                    ")",
                    (session_id, task_type),
                )
        conn.commit()
