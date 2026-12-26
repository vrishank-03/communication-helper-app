# services/jobs.py
"""
Leased background job coordination for `processing_jobs` (Phase 0.2 — C2 & C4).

Guarantees:
1. At most one active (`QUEUED` or `RUNNING`) job exists per `(session_id, task_type)`,
   enforced both transactionally (`FOR UPDATE`) and by a partial unique index.
2. Every worker write to `evaluation_sessions` is fenced by `complete_job_in_tx()`
   checking `(id, status='RUNNING', lease_owner, lease_expires_at > CURRENT_TIMESTAMP)`
   inside the same PostgreSQL transaction, preventing stale workers from overwriting state.
3. Follow-up retries derive `task_type` from authoritative session progress
   (`video_eval` / `active_question`), never from `round_number == 1`.
4. Crashed workers whose leases expire are automatically recovered (up to
   `JOB_MAX_LEASE_RECOVERIES`) when a retained video exists, or transitioned cleanly
   so the UI reset/retry controls unlock.
"""

import os
import uuid
from psycopg2.extras import RealDictCursor

from core.config import (
    JOB_MAX_LEASE_RECOVERIES,
    JOB_QUEUE_LEASE_SECONDS,
    JOB_RUNNING_LEASE_SECONDS,
    RETAINED_VIDEO_DIR,
    logger,
)
from core.database import get_conn
from core.models import safe_json
from services.storage import session_has_retained_media

ACTIVE_JOB_STATUSES = ("QUEUED", "RUNNING")


class ActiveJobLeaseError(RuntimeError):
    """Raised when an operation conflicts with a live unexpired processing job lease."""


class StaleJobLeaseError(RuntimeError):
    """Raised when a worker attempts to commit state after losing its job lease."""


def infer_task_type(
    conversation: list | None,
    state_data: dict | None = None,
    round_number: int = 1,
) -> str:
    """
    Determine whether the pending/retried video for `round_number` is INITIAL or FOLLOW_UP.

    Once the initial video for a round is evaluated, the worker appends `video_eval`
    and sets `state_data["active_question"]`, so any subsequent video in that round
    is a FOLLOW_UP.
    """
    sd = state_data if isinstance(state_data, dict) else {}
    if sd.get("active_question"):
        return "FOLLOW_UP"

    target_round = int(round_number or 1)
    for entry in (conversation or []):
        if not isinstance(entry, dict):
            continue
        if entry.get("type") == "video_eval" and int(entry.get("round") or 1) == target_round:
            return "FOLLOW_UP"

    return "INITIAL"


def get_active_job(session_id: str, *, conn=None) -> dict | None:
    """Return the live unexpired `QUEUED` or `RUNNING` job for `session_id`, or `None`."""
    if not session_id:
        return None

    sql = """
        SELECT id, session_id, task_type, round_number, question_index,
               status, idempotency_key, lease_owner, lease_expires_at,
               attempt, created_at, started_at, updated_at,
               EXTRACT(EPOCH FROM (lease_expires_at - CURRENT_TIMESTAMP)) AS lease_remaining_seconds
        FROM processing_jobs
        WHERE session_id = %s
          AND status = ANY(ARRAY['QUEUED'::text, 'RUNNING'::text])
          AND lease_expires_at > CURRENT_TIMESTAMP
        ORDER BY created_at DESC
        LIMIT 1
    """

    def _run(active_conn):
        with active_conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(sql, (session_id,))
            row = cur.fetchone()
            return dict(row) if row else None

    if conn is not None:
        return _run(conn)

    with get_conn() as managed_conn:
        return _run(managed_conn)


def has_active_job_lease(session_id: str, *, conn=None) -> bool:
    """Return True if an unexpired `QUEUED` or `RUNNING` job lease exists for `session_id`."""
    return get_active_job(session_id, conn=conn) is not None


def _expire_stale_jobs_in_tx(cur, session_id: str, note: str) -> int:
    """Mark any already-expired QUEUED/RUNNING jobs for `session_id` as FAILED."""
    cur.execute(
        """
        UPDATE processing_jobs
        SET status = 'FAILED',
            error_kind = COALESCE(error_kind, 'lease_expired'),
            error_detail = COALESCE(error_detail, %s),
            finished_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE session_id = %s
          AND status = ANY(ARRAY['QUEUED'::text, 'RUNNING'::text])
          AND (lease_expires_at IS NULL OR lease_expires_at <= CURRENT_TIMESTAMP)
        """,
        (note, session_id),
    )
    return cur.rowcount


def create_queued_job_in_tx(
    cur,
    *,
    session_id: str,
    task_type: str,
    round_number: int = 1,
    question_index: int = 0,
    idempotency_seed: str | None = None,
    queue_lease_seconds: int = JOB_QUEUE_LEASE_SECONDS,
) -> dict:
    """
    Create a `QUEUED` job row inside an existing transaction holding a lock on `evaluation_sessions`.
    Raises `ActiveJobLeaseError` if an unexpired active job already exists for `session_id`.
    """
    cur.execute(
        """
        SELECT id,
               (lease_expires_at IS NOT NULL AND lease_expires_at > CURRENT_TIMESTAMP) AS is_unexpired
        FROM processing_jobs
        WHERE session_id = %s
          AND status = ANY(ARRAY['QUEUED'::text, 'RUNNING'::text])
        FOR UPDATE
        """,
        (session_id,),
    )
    existing_rows = cur.fetchall()

    for r in existing_rows:
        is_unexpired = r["is_unexpired"] if isinstance(r, dict) else r[1]
        jid = r["id"] if isinstance(r, dict) else r[0]
        if is_unexpired:
            raise ActiveJobLeaseError(
                f"An evaluation job ({jid[:8]}) is already active for session {session_id}."
            )

    _expire_stale_jobs_in_tx(cur, session_id, "Superseded after lease expiry")

    cur.execute(
        """
        SELECT COALESCE(MAX(attempt), 0) + 1 AS next_attempt
        FROM processing_jobs
        WHERE session_id = %s
          AND task_type = %s
          AND round_number = %s
          AND question_index = %s
        """,
        (session_id, task_type, int(round_number or 1), int(question_index or 0)),
    )
    att_row = cur.fetchone()
    attempt_no = int(
        att_row["next_attempt"] if isinstance(att_row, dict) else att_row[0]
    )

    seed_part = f":{idempotency_seed[:16]}" if idempotency_seed else ""
    idempotency_key = (
        f"{session_id}:{task_type}:r{int(round_number or 1)}"
        f":q{int(question_index or 0)}{seed_part}:a{attempt_no}"
    )
    job_id = str(uuid.uuid4())

    cur.execute(
        """
        INSERT INTO processing_jobs (
            id, session_id, task_type, round_number, question_index,
            status, idempotency_key, lease_owner, lease_expires_at, attempt
        )
        VALUES (
            %s, %s, %s, %s, %s,
            'QUEUED', %s, 'queue',
            CURRENT_TIMESTAMP + make_interval(secs => %s),
            %s
        )
        """,
        (
            job_id,
            session_id,
            task_type,
            int(round_number or 1),
            int(question_index or 0),
            idempotency_key,
            int(queue_lease_seconds),
            attempt_no,
        ),
    )

    return {
        "id": job_id,
        "session_id": session_id,
        "task_type": task_type,
        "round_number": int(round_number or 1),
        "question_index": int(question_index or 0),
        "attempt": attempt_no,
        "idempotency_key": idempotency_key,
    }


def cancel_job(job_id: str, reason: str = "dispatch_cancelled") -> None:
    """Cancel a queued job when broker dispatch fails immediately after DB commit."""
    if not job_id:
        return
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE processing_jobs
                SET status = 'CANCELLED',
                    error_kind = 'dispatch_failed',
                    error_detail = %s,
                    finished_at = CURRENT_TIMESTAMP,
                    lease_expires_at = CURRENT_TIMESTAMP,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND status = 'QUEUED'
                """,
                (str(reason)[:300], job_id),
            )
        conn.commit()


def claim_job_lease(
    *,
    session_id: str,
    task_type: str,
    lease_owner: str,
    job_id: str | None = None,
    round_number: int = 1,
    question_index: int = 0,
    running_lease_seconds: int = JOB_RUNNING_LEASE_SECONDS,
) -> dict:
    """
    Atomically claim or reclaim a `RUNNING` worker lease for `(session_id, task_type)`.

    Returns a dict:
        {"acquired": True, "job_id": ..., "lease_owner": ..., "attempt": ...}
      or
        {"acquired": False, "reason": ..., "remaining_seconds": ...}
    """
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, phase, round_number, state_data "
                "FROM evaluation_sessions WHERE id = %s FOR UPDATE",
                (session_id,),
            )
            srow = cur.fetchone()
            if not srow:
                return {"acquired": False, "reason": "session_not_found"}

            if job_id:
                cur.execute(
                    """
                    SELECT *,
                           (lease_expires_at IS NOT NULL AND lease_expires_at > CURRENT_TIMESTAMP) AS is_unexpired,
                           COALESCE(EXTRACT(EPOCH FROM (lease_expires_at - CURRENT_TIMESTAMP)), 0) AS remaining_seconds
                    FROM processing_jobs
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (job_id,),
                )
                jrow = cur.fetchone()
                if not jrow:
                    return {"acquired": False, "reason": "job_not_found"}

                status = jrow["status"]
                is_unexpired = bool(jrow["is_unexpired"])

                if status in ("SUCCEEDED", "CANCELLED"):
                    return {"acquired": False, "reason": f"job_{status.lower()}"}

                if (
                    status == "RUNNING"
                    and jrow["lease_owner"] != lease_owner
                    and is_unexpired
                ):
                    rem = max(1.0, float(jrow["remaining_seconds"] or 1.0))
                    return {
                        "acquired": False,
                        "reason": "active_lease_held",
                        "remaining_seconds": rem,
                    }

                if status == "FAILED" and is_unexpired:
                    return {"acquired": False, "reason": "job_failed"}

                # Ensure no newer active job has superseded this job_id
                cur.execute(
                    """
                    SELECT id,
                           (lease_expires_at IS NOT NULL AND lease_expires_at > CURRENT_TIMESTAMP) AS is_unexpired
                    FROM processing_jobs
                    WHERE session_id = %s
                      AND id <> %s
                      AND status = ANY(ARRAY['QUEUED'::text, 'RUNNING'::text])
                    FOR UPDATE
                    """,
                    (session_id, job_id),
                )
                other_active = cur.fetchall()
                for other in other_active:
                    if other["is_unexpired"]:
                        cur.execute(
                            """
                            UPDATE processing_jobs
                            SET status = 'CANCELLED',
                                error_kind = 'superseded',
                                error_detail = 'Superseded by newer active job',
                                finished_at = CURRENT_TIMESTAMP,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s AND status = ANY(ARRAY['QUEUED'::text, 'RUNNING'::text])
                            """,
                            (job_id,),
                        )
                        conn.commit()
                        return {"acquired": False, "reason": "superseded"}

                _expire_stale_jobs_in_tx(cur, session_id, "Reclaimed by worker redelivery")

                cur.execute(
                    """
                    UPDATE processing_jobs
                    SET status = 'RUNNING',
                        lease_owner = %s,
                        started_at = COALESCE(started_at, CURRENT_TIMESTAMP),
                        finished_at = NULL,
                        lease_expires_at = CURRENT_TIMESTAMP + make_interval(secs => %s),
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = %s
                    RETURNING attempt
                    """,
                    (lease_owner, int(running_lease_seconds), job_id),
                )
                updated = cur.fetchone()
                conn.commit()
                return {
                    "acquired": True,
                    "job_id": job_id,
                    "lease_owner": lease_owner,
                    "attempt": int(updated["attempt"]) if updated else 1,
                }

            # Fallback path when invoked without an explicit job_id (e.g. direct call / legacy task)
            cur.execute(
                """
                SELECT *,
                       (lease_expires_at IS NOT NULL AND lease_expires_at > CURRENT_TIMESTAMP) AS is_unexpired,
                       COALESCE(EXTRACT(EPOCH FROM (lease_expires_at - CURRENT_TIMESTAMP)), 0) AS remaining_seconds
                FROM processing_jobs
                WHERE session_id = %s
                  AND status = ANY(ARRAY['QUEUED'::text, 'RUNNING'::text])
                ORDER BY created_at DESC
                FOR UPDATE
                """,
                (session_id,),
            )
            active_rows = cur.fetchall()
            for arow in active_rows:
                if arow["is_unexpired"]:
                    if arow["status"] == "QUEUED" and arow["task_type"] == task_type:
                        # Claim the matching queued job
                        cur.execute(
                            """
                            UPDATE processing_jobs
                            SET status = 'RUNNING',
                                lease_owner = %s,
                                started_at = COALESCE(started_at, CURRENT_TIMESTAMP),
                                lease_expires_at = CURRENT_TIMESTAMP + make_interval(secs => %s),
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                            """,
                            (lease_owner, int(running_lease_seconds), arow["id"]),
                        )
                        conn.commit()
                        return {
                            "acquired": True,
                            "job_id": arow["id"],
                            "lease_owner": lease_owner,
                            "attempt": int(arow["attempt"]),
                        }
                    if arow["lease_owner"] != lease_owner:
                        rem = max(1.0, float(arow["remaining_seconds"] or 1.0))
                        return {
                            "acquired": False,
                            "reason": "active_lease_held",
                            "remaining_seconds": rem,
                        }

            sd = safe_json(srow["state_data"], {})
            rn = int(srow["round_number"] or round_number or 1)
            q_idx = int((sd.get("active_q_index") if isinstance(sd, dict) else 0) or question_index or 0)
            created = create_queued_job_in_tx(
                cur,
                session_id=session_id,
                task_type=task_type,
                round_number=rn,
                question_index=q_idx,
            )
            cur.execute(
                """
                UPDATE processing_jobs
                SET status = 'RUNNING',
                    lease_owner = %s,
                    started_at = CURRENT_TIMESTAMP,
                    lease_expires_at = CURRENT_TIMESTAMP + make_interval(secs => %s),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                """,
                (lease_owner, int(running_lease_seconds), created["id"]),
            )
        conn.commit()
        return {
            "acquired": True,
            "job_id": created["id"],
            "lease_owner": lease_owner,
            "attempt": created["attempt"],
        }


def renew_job_lease(
    job_id: str,
    lease_owner: str,
    *,
    running_lease_seconds: int = JOB_RUNNING_LEASE_SECONDS,
) -> bool:
    """Extend `lease_expires_at` for an active `RUNNING` job still owned by `lease_owner`."""
    if not job_id or not lease_owner:
        return False
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE processing_jobs
                SET lease_expires_at = CURRENT_TIMESTAMP + make_interval(secs => %s),
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
                  AND status = 'RUNNING'
                  AND lease_owner = %s
                  AND lease_expires_at > CURRENT_TIMESTAMP
                """,
                (int(running_lease_seconds), job_id, lease_owner),
            )
            ok = cur.rowcount == 1
        conn.commit()
    return ok


def complete_job_in_tx(
    cur,
    *,
    job_id: str,
    lease_owner: str,
    outcome_status: str = "SUCCEEDED",
    error_kind: str | None = None,
    error_detail: str | None = None,
) -> None:
    """
    Fence a worker state write by verifying and finalizing its active lease in the same transaction.
    Raises `StaleJobLeaseError` if the lease expired, was cancelled, or belongs to another worker.
    """
    if outcome_status not in ("SUCCEEDED", "FAILED"):
        raise ValueError(f"Invalid terminal job status: {outcome_status}")

    cur.execute(
        """
        UPDATE processing_jobs
        SET status = %s,
            error_kind = %s,
            error_detail = %s,
            finished_at = CURRENT_TIMESTAMP,
            lease_expires_at = CURRENT_TIMESTAMP,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = %s
          AND status = 'RUNNING'
          AND lease_owner = %s
          AND lease_expires_at > CURRENT_TIMESTAMP
        """,
        (
            outcome_status,
            error_kind,
            str(error_detail)[:300] if error_detail else None,
            job_id,
            lease_owner,
        ),
    )
    if cur.rowcount != 1:
        raise StaleJobLeaseError(
            f"Stale or expired worker lease for job {job_id} (owner={lease_owner}). Aborting session write."
        )


def enqueue_retry_submission(
    session_id: str,
    *,
    dispatch_fn=None,
    retained_video_dir=RETAINED_VIDEO_DIR,
) -> dict:
    """
    Atomically transition an `ERROR` session to `PROCESSING_VIDEO` with a leased job
    using the true `task_type` (`INITIAL` vs `FOLLOW_UP`), then dispatch to Celery.
    """
    retained_path = os.path.join(str(retained_video_dir), f"{session_id}.mp4")
    if not os.path.exists(retained_path) and not session_has_retained_media(
        session_id, retained_video_dir=retained_video_dir
    ):
        raise ValueError(
            "The retained video for this session is no longer available. "
            "Please click 'Start Fresh (Upload new video)' to upload again."
        )

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, phase, round_number, conversation, state_data "
                "FROM evaluation_sessions WHERE id = %s FOR UPDATE",
                (session_id,),
            )
            row = cur.fetchone()
            if not row:
                raise RuntimeError(f"Session {session_id} not found.")

            active = get_active_job(session_id, conn=conn)
            if active is not None:
                return {
                    "dispatched": False,
                    "reason": "already_active",
                    "job_id": active["id"],
                    "task_type": active["task_type"],
                }

            if row["phase"] == "PROCESSING_VIDEO":
                return {
                    "dispatched": False,
                    "reason": "already_processing",
                    "job_id": None,
                    "task_type": None,
                }

            if row["phase"] != "ERROR":
                raise ValueError(
                    f"Session {session_id} is currently in phase '{row['phase']}' and cannot be retried."
                )

            conv = safe_json(row["conversation"], [])
            if not isinstance(conv, list):
                conv = []
            sd = safe_json(row["state_data"], {})
            if not isinstance(sd, dict):
                sd = {}
            round_no = int(row["round_number"] or 1)
            q_index = int(sd.get("active_q_index", 0) or 0)
            task_type = infer_task_type(conv, sd, round_no)

            job = create_queued_job_in_tx(
                cur,
                session_id=session_id,
                task_type=task_type,
                round_number=round_no,
                question_index=q_index,
                idempotency_seed="retry",
            )
            cur.execute(
                "UPDATE evaluation_sessions "
                "SET phase = 'PROCESSING_VIDEO', updated_at = CURRENT_TIMESTAMP "
                "WHERE id = %s",
                (session_id,),
            )
        conn.commit()

    if dispatch_fn is None:
        from worker.task import process_video_submission
        dispatch_fn = process_video_submission.delay

    try:
        dispatch_fn(
            session_id=session_id,
            file_path=None,
            task_type=task_type,
            job_id=job["id"],
        )
    except Exception as exc:
        logger.error(f"services.jobs - Broker dispatch failed on retry for {session_id}: {exc}")
        cancel_job(job["id"], reason=str(exc))
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE evaluation_sessions "
                    "SET phase = 'ERROR', updated_at = CURRENT_TIMESTAMP "
                    "WHERE id = %s AND phase = 'PROCESSING_VIDEO'",
                    (session_id,),
                )
            conn.commit()
        raise

    return {
        "dispatched": True,
        "job_id": job["id"],
        "task_type": task_type,
    }


def recover_expired_leases(
    session_id: str | None = None,
    *,
    dispatch_fn=None,
    retained_video_dir=RETAINED_VIDEO_DIR,
    max_recoveries: int = JOB_MAX_LEASE_RECOVERIES,
) -> list[dict]:
    """
    Inspect expired `QUEUED`/`RUNNING` job leases (e.g. from a crashed worker).

    - If the session is still `PROCESSING_VIDEO`, a retained video exists on disk,
      and `attempt <= max_recoveries`, automatically re-queues the job once.
    - Otherwise, marks the expired job `FAILED` so `has_active_job_lease()` becomes False
      and the UI unlocks safe reset/retry options.
    """
    actions: list[dict] = []
    requeue_targets: list[dict] = []

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            params = []
            where_session = ""
            if session_id:
                where_session = "AND j.session_id = %s"
                params.append(session_id)

            cur.execute(
                f"""
                SELECT j.id, j.session_id, j.task_type, j.attempt, j.status
                FROM processing_jobs j
                WHERE j.status = ANY(ARRAY['QUEUED'::text, 'RUNNING'::text])
                  AND (j.lease_expires_at IS NULL OR j.lease_expires_at <= CURRENT_TIMESTAMP)
                  {where_session}
                ORDER BY j.created_at ASC
                FOR UPDATE SKIP LOCKED
                """,
                tuple(params),
            )
            expired_jobs = cur.fetchall()

            for job in expired_jobs:
                cur.execute(
                    "SELECT phase FROM evaluation_sessions WHERE id = %s FOR UPDATE",
                    (job["session_id"],),
                )
                srow = cur.fetchone()
                s_phase = srow["phase"] if srow else None
                retained_file = os.path.join(
                    str(retained_video_dir), f"{job['session_id']}.mp4"
                )
                has_retained = os.path.exists(retained_file) or session_has_retained_media(
                    job["session_id"],
                    task_type=job["task_type"],
                    retained_video_dir=retained_video_dir,
                )
                can_auto_requeue = (
                    s_phase == "PROCESSING_VIDEO"
                    and has_retained
                    and int(job["attempt"] or 1) <= int(max_recoveries)
                )

                if can_auto_requeue:
                    new_attempt = int(job["attempt"] or 1) + 1
                    cur.execute(
                        """
                        UPDATE processing_jobs
                        SET status = 'QUEUED',
                            attempt = %s,
                            lease_owner = 'lease_recovery',
                            lease_expires_at = CURRENT_TIMESTAMP + make_interval(secs => %s),
                            error_kind = 'lease_expired_recovered',
                            error_detail = 'Automatically re-queued after worker lease expired',
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        (new_attempt, int(JOB_QUEUE_LEASE_SECONDS), job["id"]),
                    )
                    requeue_targets.append(
                        {
                            "job_id": job["id"],
                            "session_id": job["session_id"],
                            "task_type": job["task_type"],
                            "attempt": new_attempt,
                            "action": "requeued",
                        }
                    )
                else:
                    cur.execute(
                        """
                        UPDATE processing_jobs
                        SET status = 'FAILED',
                            error_kind = 'lease_expired',
                            error_detail = 'Worker lease expired before completion',
                            finished_at = CURRENT_TIMESTAMP,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = %s
                        """,
                        (job["id"],),
                    )
                    actions.append(
                        {
                            "job_id": job["id"],
                            "session_id": job["session_id"],
                            "task_type": job["task_type"],
                            "attempt": int(job["attempt"] or 1),
                            "action": "expired_failed",
                        }
                    )
        conn.commit()

    if requeue_targets:
        if dispatch_fn is None:
            from worker.task import process_video_submission
            dispatch_fn = process_video_submission.delay

        for item in requeue_targets:
            try:
                dispatch_fn(
                    session_id=item["session_id"],
                    file_path=None,
                    task_type=item["task_type"],
                    job_id=item["job_id"],
                )
                logger.warning(
                    f"services.jobs - Re-queued expired lease job {item['job_id'][:8]} "
                    f"for session {item['session_id']} (attempt {item['attempt']})"
                )
                actions.append(item)
            except Exception as exc:
                logger.error(
                    f"services.jobs - Could not dispatch recovered job {item['job_id'][:8]}: {exc}"
                )
                with get_conn() as conn:
                    with conn.cursor() as cur:
                        cur.execute(
                            """
                            UPDATE processing_jobs
                            SET status = 'FAILED',
                                error_kind = 'lease_recovery_dispatch_failed',
                                error_detail = %s,
                                finished_at = CURRENT_TIMESTAMP,
                                lease_expires_at = CURRENT_TIMESTAMP,
                                updated_at = CURRENT_TIMESTAMP
                            WHERE id = %s
                            """,
                            (str(exc)[:300], item["job_id"]),
                        )
                    conn.commit()
                item["action"] = "recovery_dispatch_failed"
                actions.append(item)

    return actions
