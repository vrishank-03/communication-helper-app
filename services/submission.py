# services/submission.py
"""
Video submission: streaming temp write + `ffprobe` preflight validation + SHA-256 dedup
+ pluggable `media_objects` persistence + leased job creation + safe rollback.
"""

import json
import os
import tempfile
import uuid

from psycopg2.extras import RealDictCursor

from core.config import (
    SECURITY_FLAG_REASON,
    VIDEO_MAX_DURATION_SECONDS,
    VIDEO_MAX_SIZE_MB,
    VIDEO_MIN_DURATION_SECONDS,
    logger,
)
from core.database import get_conn
from core.models import safe_json
from services.jobs import (
    ActiveJobLeaseError,
    create_queued_job_in_tx,
    get_active_job,
    infer_task_type,
)
from services.media import validate_video_submission
from services.storage import (
    delete_media_object,
    get_storage_backend,
    infer_video_content_type,
    store_media_file,
)

_UPLOAD_STREAM_CHUNK_BYTES = 1024 * 1024  # 1 MiB


def _stream_uploaded_file_to_temp(uploaded_file, suffix: str) -> str:
    """Stream an uploaded file object to a temporary file in 1 MiB chunks."""
    if hasattr(uploaded_file, "seek"):
        try:
            uploaded_file.seek(0)
        except Exception:
            pass

    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", delete=False, suffix=suffix) as tmp:
            tmp_path = tmp.name
            if hasattr(uploaded_file, "read"):
                while True:
                    chunk = uploaded_file.read(_UPLOAD_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    tmp.write(chunk)
            elif hasattr(uploaded_file, "getvalue"):
                tmp.write(uploaded_file.getvalue())
            else:
                raise TypeError("Unsupported uploaded_file object; expected read() or getvalue().")
        return tmp_path
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise


def submit_video(
    uploaded_file,
    session_id: str,
    educator_id: str,
    task_type: str,
    conversation: list,
    *,
    return_job: bool = False,
    storage_backend=None,
):
    """
    Stream upload to temp disk, run `validate_video_submission` preflight BEFORE creating
    any DB rows or Celery jobs, store via `store_media_file(...)`, atomically link
    `submissions.media_object_id` and acquire a `QUEUED` processing job lease.

    Returns `legacy_path_or_key` (or `(legacy_path_or_key, job_id)` when `return_job=True`).
    """
    if not session_id or not educator_id:
        logger.error("services.submission - Invalid session or unauthenticated user.")
        raise RuntimeError("Invalid session or unauthenticated user.")

    logger.debug(f"services.submission - Processing video for session {session_id}")

    raw_filename = getattr(uploaded_file, "name", None) or "submission.mp4"
    extension = os.path.splitext(raw_filename)[1].lower()
    if extension not in {".mp4", ".mov", ".webm"}:
        extension = ".mp4"

    raw_mime = getattr(uploaded_file, "type", None) or ""
    content_type = raw_mime.strip() or infer_video_content_type(raw_filename)

    tmp_path = None
    job_id = None
    media_obj = None
    active_backend = None

    try:
        # 1. Stream upload to scratch file & run ffprobe/size/duration/audio/video preflight FIRST
        tmp_path = _stream_uploaded_file_to_temp(uploaded_file, suffix=extension)
        probe = validate_video_submission(
            tmp_path,
            max_size_mb=VIDEO_MAX_SIZE_MB,
            min_duration_s=VIDEO_MIN_DURATION_SECONDS,
            max_duration_s=VIDEO_MAX_DURATION_SECONDS,
        )
        file_hash = probe.sha256

        # 2. Serialize against session row, run SHA-256 duplicate/plagiarism check, then store media
        with get_conn() as conn:
            try:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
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
                            logger.warning(
                                f"services.submission - Honest duplicate by {educator_id}"
                            )
                            raise ValueError(
                                "It looks like you just uploaded the exact same video file again. "
                                "Please record a fresh response for this question!"
                            )
                        else:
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

                    # ── Persist media object + register submission + leased QUEUED job ──
                    active_backend = (
                        storage_backend
                        if storage_backend is not None
                        else get_storage_backend()
                    )
                    media_obj = store_media_file(
                        tmp_path,
                        session_id=session_id,
                        filename=raw_filename,
                        content_type=content_type,
                        probe_result=probe,
                        sha256=file_hash,
                        storage_backend=active_backend,
                        cur=cur,
                    )

                    cur.execute(
                        "INSERT INTO submissions "
                        "(id, session_id, educator_id, file_sha256, task_type, media_object_id) "
                        "VALUES (%s, %s, %s, %s, %s, %s)",
                        (
                            str(uuid.uuid4()),
                            session_id,
                            educator_id,
                            file_hash,
                            task_type,
                            media_obj["id"],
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
                    f"services.submission - Registered video {file_hash[:12]} "
                    f"(media={str(media_obj['id'])[:8]}) with job {job_id[:8]}"
                )
            except Exception as e:
                conn.rollback()
                if media_obj and active_backend is not None:
                    try:
                        active_backend.delete_object(media_obj["object_key"])
                    except Exception as cleanup_exc:
                        logger.warning(
                            f"services.submission - Could not roll back stored media object "
                            f"{media_obj.get('object_key')}: {cleanup_exc}"
                        )
                logger.error(f"services.submission - DB transaction failed: {e}")
                raise

        # Keep legacy path/key populated for backward-compatible callers
        if media_obj["storage_backend"] == "LOCAL" and active_backend is not None:
            local_src = active_backend.get_playback_source(media_obj["object_key"])
            legacy_ref = str(local_src) if local_src is not None else media_obj["object_key"]
        else:
            legacy_ref = media_obj["object_key"]

        return (legacy_ref, job_id) if return_job else legacy_ref

    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
                logger.debug(f"services.submission - Cleaned up upload scratch file {tmp_path}")
            except OSError:
                pass


def revert_submission(session_id: str, *, cancel_job_id: str | None = None):
    """
    Rollback the database state if Celery fails to accept the task or after a worker lease expires.
    Refuses to reset when an active worker lease is running (unless cancelling a failed dispatch).
    """
    logger.warning(
        f"services.submission - Reverting submission for session {session_id}"
    )
    orphan_media_ids: list[str] = []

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
                    ") RETURNING media_object_id",
                    (session_id, task_type),
                )
                for deleted_row in cur.fetchall():
                    mid = (
                        deleted_row.get("media_object_id")
                        if isinstance(deleted_row, dict)
                        else deleted_row[0]
                    )
                    if mid:
                        orphan_media_ids.append(str(mid))
        conn.commit()

    for mid in orphan_media_ids:
        try:
            delete_media_object(mid)
        except Exception as cleanup_exc:
            logger.warning(
                f"services.submission - Could not delete reverted media object {mid}: {cleanup_exc}"
            )
