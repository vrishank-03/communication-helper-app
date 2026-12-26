# tests/test_phase_0_2_bugs.py
"""
Phase 0.2 Regression & Integration Tests covering Critical Bugs C1, C2, C4, and C5.

All DB integration tests isolate their test records under unique `TEST_P02_*` prefixes
and delete only those records in `tearDown()`, leaving live `oll_eval` data untouched.
"""

from datetime import datetime, timezone
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import uuid

import psycopg2
from psycopg2.extras import RealDictCursor
from streamlit.testing.v1 import AppTest

from core.config import ADMIN_PENDING_PHASES, COMPLETED_PHASES, FAILSAFE_MODEL
from core.database import get_conn
from core.models import safe_json
from services import auth
from services.admin_auth import create_admin
from services.jobs import (
    ActiveJobLeaseError,
    StaleJobLeaseError,
    claim_job_lease,
    create_queued_job_in_tx,
    enqueue_retry_submission,
    has_active_job_lease,
    infer_task_type,
    recover_expired_leases,
)
from services.review import ReviewError, SESSION_ACTIONS, resolve_session
from services.submission import revert_submission
from ui import admin as admin_ui
from worker import task as worker_task
from worker.celery_app import celery_app


class _DBTestMixin:
    """Helper mixin creating and cleaning isolated `TEST_P02_*` rows in PostgreSQL."""

    def setUp(self):
        self._test_prefix = f"TEST_P02_{uuid.uuid4().hex[:8].upper()}"
        self._educator_ids: list[str] = []
        self._session_ids: list[str] = []
        self._admin_ids: list[str] = []

    def tearDown(self):
        if not self._session_ids and not self._educator_ids and not self._admin_ids:
            return
        with get_conn() as conn:
            with conn.cursor() as cur:
                if self._session_ids:
                    cur.execute(
                        "DELETE FROM processing_jobs WHERE session_id = ANY(%s)",
                        (self._session_ids,),
                    )
                    cur.execute(
                        "DELETE FROM evaluation_flags WHERE session_id = ANY(%s)",
                        (self._session_ids,),
                    )
                    cur.execute(
                        "DELETE FROM submissions WHERE session_id = ANY(%s)",
                        (self._session_ids,),
                    )
                    cur.execute(
                        "DELETE FROM evaluation_sessions WHERE id = ANY(%s)",
                        (self._session_ids,),
                    )
                if self._educator_ids:
                    cur.execute(
                        "DELETE FROM educators WHERE id = ANY(%s)",
                        (self._educator_ids,),
                    )
                if self._admin_ids:
                    cur.execute("SET LOCAL app.audit_test_cleanup = 'allow'")
                    cur.execute(
                        "DELETE FROM admin_audit_log WHERE admin_id::text = ANY(%s) OR target_id = ANY(%s)",
                        (self._admin_ids, self._admin_ids + self._session_ids),
                    )
                    cur.execute(
                        "DELETE FROM auth_sessions WHERE subject_id = ANY(%s)",
                        (self._admin_ids,),
                    )
                    cur.execute(
                        "DELETE FROM admins WHERE id::text = ANY(%s)",
                        (self._admin_ids,),
                    )
            conn.commit()

    def _create_reviewer_admin(self) -> dict:
        admin = create_admin(
            name="Test Master Trainer",
            email=f"{self._test_prefix.lower()}@p02.test.local",
            password="ReviewerPassword#2026",
            role="REVIEWER",
            reason=f"test {self._test_prefix}",
        )
        self._admin_ids.append(admin["id"])
        return admin

    def _create_educator(self, suffix="ED1") -> str:
        ed_id = f"{self._test_prefix}_{suffix}"
        self._educator_ids.append(ed_id)
        auth.ensure_educator(ed_id, f"Test Educator {suffix}")
        return ed_id

    def _create_session(
        self,
        ed_id: str,
        *,
        phase: str = "AWAITING_VIDEO",
        round_number: int = 1,
        conversation: list | None = None,
        state_data: dict | None = None,
        age_minutes: int = 0,
    ) -> str:
        sid = f"{self._test_prefix}_SES_{len(self._session_ids) + 1}"
        self._session_ids.append(sid)
        conv = conversation if conversation is not None else [{"type": "scenario", "content": "Test scenario."}]
        sd = state_data if state_data is not None else {}
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO evaluation_sessions (
                        id, educator_id, scenario, nonce, phase, round_number,
                        conversation, state_data, created_at, updated_at
                    )
                    VALUES (
                        %s, %s, 'Test scenario.', '123456', %s, %s,
                        %s::jsonb, %s::jsonb,
                        CURRENT_TIMESTAMP - make_interval(mins => %s),
                        CURRENT_TIMESTAMP - make_interval(mins => %s)
                    )
                    """,
                    (
                        sid,
                        ed_id,
                        phase,
                        round_number,
                        json.dumps(conv),
                        json.dumps(sd),
                        int(age_minutes),
                        int(age_minutes),
                    ),
                )
            conn.commit()
        return sid

    def _fetch_session(self, sid: str) -> dict:
        with get_conn() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT * FROM evaluation_sessions WHERE id = %s", (sid,))
                row = cur.fetchone()
                return dict(row) if row else {}


class TestC1EscalatedConduct(_DBTestMixin, unittest.TestCase):
    """Bug C1: ESCALATED_CONDUCT crashed admin queue, had no actions/rendering, and locked out educators."""

    def test_c1_admin_phase_mapping_and_queue_handle_escalated_conduct(self):
        self.assertEqual(set(ADMIN_PENDING_PHASES), set(admin_ui._PHASE_TO_KIND.keys()))
        self.assertEqual(admin_ui._PHASE_TO_KIND["ESCALATED_CONDUCT"], "conduct")
        self.assertIn("CONDUCT_CONFIRMED", SESSION_ACTIONS)
        self.assertIn("CONDUCT_CLEARED", SESSION_ACTIONS)

        sample_session = {
            "id": "CONDUCT_SES_01",
            "educator_id": "EMP-900",
            "educator_name": "Demo Educator",
            "phase": "ESCALATED_CONDUCT",
            "created_at": datetime.now(timezone.utc),
            "updated_at": datetime.now(timezone.utc),
            "state_data": {},
            "flags": [],
            "conversation": [
                {"type": "scenario", "content": "Grade 4 robotics task."},
                {"type": "answer", "content": "[Video queued]"},
                {
                    "type": "conduct_flag",
                    "round": 1,
                    "severity": "HIGH",
                    "categories": ["PROFANITY", "HARASSMENT_OR_BULLYING"],
                    "evidence": ["exact flagged quote from transcript"],
                    "rationale": "Educator directed demeaning language toward students.",
                },
            ],
        }
        item = admin_ui._session_item(sample_session)
        self.assertEqual(item["kind"], "conduct")
        self.assertIn("HIGH", item["summary"])
        self.assertIn("PROFANITY", item["summary"])
        self.assertIn("demeaning language", item["summary"])

        queue = admin_ui._build_queue([sample_session], [])
        self.assertEqual(len(queue["conduct"]), 1)

    def test_c1_conduct_flag_renders_for_admin_and_withholds_from_educator(self):
        def _admin_view():
            from ui.conversation import render_conversation

            render_conversation(
                [
                    {
                        "type": "conduct_flag",
                        "round": 1,
                        "severity": "HIGH",
                        "categories": ["PROFANITY"],
                        "evidence": ["verbatim bad phrase"],
                        "rationale": "Unacceptable classroom language.",
                    }
                ],
                include_internal=True,
            )

        at_admin = AppTest.from_function(_admin_view).run(timeout=10)
        self.assertFalse(at_admin.exception)
        self.assertEqual(len(at_admin.error), 1)
        self.assertIn("HIGH", at_admin.error[0].value)
        self.assertIn("PROFANITY", at_admin.error[0].value)
        self.assertIn("Unacceptable classroom language.", at_admin.error[0].value)
        self.assertEqual(len(at_admin.code), 1)
        self.assertIn("verbatim bad phrase", at_admin.code[0].value)

        def _educator_view():
            from ui.conversation import render_conversation

            render_conversation(
                [
                    {
                        "type": "conduct_flag",
                        "round": 1,
                        "severity": "HIGH",
                        "categories": ["PROFANITY"],
                        "evidence": ["verbatim bad phrase"],
                        "rationale": "Unacceptable classroom language.",
                    }
                ],
                include_internal=False,
            )

        at_ed = AppTest.from_function(_educator_view).run(timeout=10)
        self.assertFalse(at_ed.exception)
        self.assertEqual(len(at_ed.error), 0)
        self.assertEqual(len(at_ed.code), 0)

    def test_c1_resolve_conduct_hold_requires_note_and_transitions_cleanly(self):
        ed_id = self._create_educator("C1")
        conv = [
            {"type": "scenario", "content": "Test scenario."},
            {"type": "answer", "content": "[Video queued]"},
            {
                "type": "conduct_flag",
                "round": 1,
                "severity": "MEDIUM",
                "categories": ["PROFANITY"],
                "evidence": ["mild phrase"],
                "rationale": "Borderline phrasing.",
            },
        ]
        sid_reject = self._create_session(
            ed_id, phase="ESCALATED_CONDUCT", conversation=list(conv)
        )
        sid_clear = self._create_session(
            ed_id,
            phase="ESCALATED_CONDUCT",
            conversation=list(conv),
            state_data={"active_question": "Follow-up probe?", "active_q_index": 1},
        )
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO submissions (id, session_id, educator_id, file_sha256, task_type) "
                    "VALUES (%s, %s, %s, %s, 'FOLLOW_UP')",
                    (str(uuid.uuid4()), sid_clear, ed_id, f"sha_{uuid.uuid4().hex}"),
                )
            conn.commit()

        reviewer = self._create_reviewer_admin()

        # Both confirm and clear require a mandatory note
        with self.assertRaises(ReviewError):
            resolve_session(sid_reject, "CONDUCT_CONFIRMED", "", admin=reviewer)
        with self.assertRaises(ReviewError):
            resolve_session(sid_clear, "CONDUCT_CLEARED", "   ", admin=reviewer)

        # Confirm rejection
        new_phase_1 = resolve_session(
            sid_reject,
            "CONDUCT_CONFIRMED",
            "Confirmed violation of classroom conduct policy.",
            admin=reviewer,
        )
        self.assertEqual(new_phase_1, "REJECTED")
        row1 = self._fetch_session(sid_reject)
        self.assertEqual(row1["phase"], "REJECTED")

        # Clear/reopen returns to FOLLOW_UP (since active_question is present), preserves conduct_flag,
        # drops unprocessed answer marker + submission hash, and appends admin_review.
        new_phase_2 = resolve_session(
            sid_clear,
            "CONDUCT_CLEARED",
            "False positive on technical terminology; cleared to resubmit follow-up.",
            admin=reviewer,
        )
        self.assertEqual(new_phase_2, "FOLLOW_UP")
        row2 = self._fetch_session(sid_clear)
        self.assertEqual(row2["phase"], "FOLLOW_UP")
        updated_conv = safe_json(row2["conversation"], [])
        types_in_conv = [e.get("type") for e in updated_conv]
        self.assertNotIn("answer", types_in_conv)
        self.assertIn("conduct_flag", types_in_conv)
        self.assertEqual(updated_conv[-1]["type"], "admin_review")
        self.assertEqual(updated_conv[-1]["action"], "CONDUCT_CLEARED")

        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM submissions WHERE session_id = %s",
                    (sid_clear,),
                )
                self.assertEqual(cur.fetchone()[0], 0)

    def test_c1_educator_not_permanently_locked_out_by_stale_conduct_hold(self):
        self.assertIn("ESCALATED_CONDUCT", auth.TERMINAL_PHASES)
        self.assertIn("ESCALATED_CONDUCT", COMPLETED_PHASES)

        ed_id = self._create_educator("C1LOCK")
        # Stale ESCALATED_CONDUCT session older than 15-minute result window
        sid = self._create_session(ed_id, phase="ESCALATED_CONDUCT", age_minutes=30)

        # Must NOT permanently trap educator in an unresolvable session
        self.assertIsNone(auth.find_active_session(ed_id))

        # If an admin later clears the conduct hold, find_active_session resumes it cleanly
        reviewer = self._create_reviewer_admin()
        resolve_session(sid, "CONDUCT_CLEARED", "Cleared after manual review.", admin=reviewer)
        resumed = auth.find_active_session(ed_id)
        self.assertIsNotNone(resumed)
        self.assertEqual(resumed["id"], sid)
        self.assertEqual(resumed["phase"], "AWAITING_VIDEO")


class TestC2FollowUpRetry(_DBTestMixin, unittest.TestCase):
    """Bug C2: Retrying a failed follow-up sent task_type='INITIAL' (round_number==1) and got skipped."""

    def test_c2_infer_task_type_ignores_round_number_trap(self):
        initial_conv = [
            {"type": "scenario", "content": "Scenario text"},
            {"type": "answer", "content": "[Video queued]"},
        ]
        self.assertEqual(infer_task_type(initial_conv, {}, round_number=1), "INITIAL")

        followup_conv = [
            {"type": "scenario", "content": "Scenario text"},
            {"type": "answer", "content": "[Video queued]"},
            {"type": "video_eval", "round": 1, "scores": {"pedagogy_score": 7}},
            {"type": "question", "round": 1, "index": 1, "content": "Follow-up Q1"},
            {"type": "answer", "content": "[Video queued]"},
        ]
        # Even when state_data is empty and round_number == 1, video_eval proves FOLLOW_UP!
        self.assertEqual(infer_task_type(followup_conv, {}, round_number=1), "FOLLOW_UP")
        self.assertEqual(
            infer_task_type([], {"active_question": "Follow-up Q1"}, round_number=1),
            "FOLLOW_UP",
        )

    def test_c2_followup_retry_dispatches_followup_and_worker_evaluates_it(self):
        ed_id = self._create_educator("C2")
        followup_conv = [
            {"type": "scenario", "content": "Explain Power Blox to Grade 3."},
            {"type": "answer", "content": "[Video queued]"},
            {
                "type": "video_eval",
                "round": 1,
                "scores": {
                    "pedagogy_score": 8,
                    "tech_accuracy_score": 8,
                    "communication_score": 8,
                    "strengths": "Clear analogy.",
                    "weaknesses": "Check battery load explanation.",
                    "transcript": "Initial spoken explanation.",
                    "_used_model": "gemini-3.8-flash",
                    "_low_confidence": False,
                },
            },
            {
                "type": "question",
                "round": 1,
                "index": 1,
                "content": "Why can the red LED stay on when the motor stalls?",
            },
            {"type": "answer", "content": "[Video queued]"},
        ]
        state_data = {
            "active_question": "Why can the red LED stay on when the motor stalls?",
            "active_q_index": 1,
            "consecutive_insufficient": 0,
            "total_videos_submitted": 1,
            "last_error": {
                "reason": "upstream_unavailable",
                "task_type": "FOLLOW_UP",
                "attempt": 1,
            },
        }
        sid = self._create_session(
            ed_id,
            phase="ERROR",
            round_number=1,
            conversation=followup_conv,
            state_data=state_data,
        )

        with tempfile.TemporaryDirectory() as tmp_retained_dir:
            retained_video = os.path.join(tmp_retained_dir, f"{sid}.mp4")
            with open(retained_video, "wb") as vf:
                vf.write(b"fake-mp4-video-bytes-for-followup-retry")

            dispatched_calls = []

            def _capture_dispatch(**kwargs):
                dispatched_calls.append(kwargs)

            retry_info = enqueue_retry_submission(
                sid,
                dispatch_fn=_capture_dispatch,
                retained_video_dir=tmp_retained_dir,
            )

            self.assertTrue(retry_info["dispatched"])
            self.assertEqual(retry_info["task_type"], "FOLLOW_UP")
            self.assertEqual(len(dispatched_calls), 1)
            self.assertEqual(dispatched_calls[0]["task_type"], "FOLLOW_UP")
            self.assertIsNone(dispatched_calls[0]["file_path"])
            self.assertEqual(dispatched_calls[0]["job_id"], retry_info["job_id"])

            # Session phase in PostgreSQL must immediately be PROCESSING_VIDEO
            self.assertEqual(self._fetch_session(sid)["phase"], "PROCESSING_VIDEO")

            # Now execute the worker directly against this retried FOLLOW_UP job (mocking Gemini)
            fake_remote = MagicMock()
            fake_remote.name = "files/mock-followup"
            fake_remote.state.name = "ACTIVE"

            mock_responses = [
                (
                    {
                        "transcript": "The red LED draws tiny current while the BO motor needs much higher current under load, so a weak 9V battery drops voltage under load.",
                        "duration_seconds": 45.0,
                        "word_count": 25,
                        "content_type": "CLASSROOM_TEACHING_SPEECH",
                        "moderation": {
                            "severity": "NONE",
                            "categories": [],
                            "directed_at_students": False,
                            "evidence": "",
                        },
                    },
                    "gemini-3.8-flash",
                ),
                (
                    {
                        "severity": "NONE",
                        "categories": [],
                        "directed_at_students": False,
                        "involves_minors": False,
                        "educator_is_source": True,
                        "evidence": [],
                        "rationale": "Clean classroom explanation.",
                        "confidence": "HIGH",
                    },
                    "gemini-3.8-flash",
                ),
                (
                    {
                        "addresses_question": True,
                        "quality": "SATISFACTORY",
                        "score": 9,
                        "assessment": "Accurately distinguishes LED current draw from motor load.",
                        "key_insight": "Clear load-drop intuition.",
                        "model_answer": "Sample model answer.",
                    },
                    "gemini-3.8-flash",
                ),
                (
                    {
                        "decision": "CERTIFIED",
                        "pedagogy_score": 9,
                        "pedagogy_reasoning": "Age-appropriate and structured.",
                        "tech_accuracy_score": 9,
                        "tech_accuracy_reasoning": "Correct 9V load behavior.",
                        "communication_score": 9,
                        "communication_reasoning": "Clear and calm.",
                        "round_summary": "Strong performance across both videos.",
                        "improvement_areas": "None.",
                    },
                    "gemini-3.8-flash",
                ),
            ]

            with (
                patch.object(worker_task, "RETAINED_VIDEO_DIR", tmp_retained_dir),
                patch.object(worker_task.gemini_client.files, "upload", return_value=fake_remote),
                patch.object(worker_task.gemini_client.files, "delete", return_value=None),
                patch.object(worker_task, "call_model", side_effect=mock_responses),
            ):
                outcome = worker_task.process_video_submission.run(
                    session_id=sid,
                    file_path=None,
                    task_type=retry_info["task_type"],
                    job_id=retry_info["job_id"],
                )

            self.assertNotIn("skipped", outcome)
            self.assertEqual(outcome["phase"], "CERTIFIED")
            final_row = self._fetch_session(sid)
            self.assertEqual(final_row["phase"], "CERTIFIED")
            final_conv = safe_json(final_row["conversation"], [])
            self.assertTrue(any(e.get("type") == "answer_eval" for e in final_conv))
            self.assertTrue(any(e.get("type") == "round_decision" for e in final_conv))


class TestC4JobLeasesAndFencing(_DBTestMixin, unittest.TestCase):
    """Bug C4: Duplicate parallel Celery jobs, 360s vs 900s reset race, and unfenced stale writes."""

    def test_c4_celery_late_acks_and_worker_lost_rejection_enabled(self):
        self.assertTrue(celery_app.conf.task_acks_late)
        self.assertTrue(celery_app.conf.task_reject_on_worker_lost)
        self.assertEqual(celery_app.conf.worker_prefetch_multiplier, 1)

    def test_c4_active_lease_blocks_duplicate_jobs_partial_index_and_premature_reset(self):
        ed_id = self._create_educator("C4")
        sid = self._create_session(ed_id, phase="PROCESSING_VIDEO")

        with get_conn() as conn:
            with conn.cursor() as cur:
                job = create_queued_job_in_tx(
                    cur,
                    session_id=sid,
                    task_type="INITIAL",
                    round_number=1,
                    question_index=0,
                )
            conn.commit()

        self.assertTrue(has_active_job_lease(sid))

        # 1. Second transactional enqueue must raise ActiveJobLeaseError
        with get_conn() as conn:
            with conn.cursor() as cur:
                with self.assertRaises(ActiveJobLeaseError):
                    create_queued_job_in_tx(
                        cur,
                        session_id=sid,
                        task_type="INITIAL",
                        round_number=1,
                        question_index=0,
                    )
            conn.rollback()

        # 2. Raw SQL duplicate active INSERT is also blocked by PostgreSQL partial unique index
        with get_conn() as conn:
            with conn.cursor() as cur:
                with self.assertRaises(psycopg2.IntegrityError):
                    cur.execute(
                        """
                        INSERT INTO processing_jobs (
                            id, session_id, task_type, status, idempotency_key,
                            lease_owner, lease_expires_at
                        )
                        VALUES (
                            %s, %s, 'INITIAL', 'RUNNING', %s,
                            'rogue_worker', CURRENT_TIMESTAMP + interval '60 seconds'
                        )
                        """,
                        (str(uuid.uuid4()), sid, f"rogue_{uuid.uuid4().hex}"),
                    )
            conn.rollback()

        # 3. Educator reset (`revert_submission`) MUST fail while active lease is running
        with self.assertRaises(ActiveJobLeaseError):
            revert_submission(sid)

        # 3b. Claiming the QUEUED lease succeeds for worker_1, and blocks a second concurrent worker_2
        c1 = claim_job_lease(
            session_id=sid,
            task_type="INITIAL",
            lease_owner="worker_1",
            job_id=job["id"],
        )
        self.assertTrue(c1["acquired"])
        c2 = claim_job_lease(
            session_id=sid,
            task_type="INITIAL",
            lease_owner="worker_2",
            job_id=job["id"],
        )
        self.assertFalse(c2["acquired"])
        self.assertEqual(c2["reason"], "active_lease_held")

        # 4. Once lease expires, reset succeeds cleanly
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE processing_jobs SET lease_expires_at = CURRENT_TIMESTAMP - interval '5 seconds' "
                    "WHERE id = %s",
                    (job["id"],),
                )
            conn.commit()

        self.assertFalse(has_active_job_lease(sid))
        revert_submission(sid)
        self.assertEqual(self._fetch_session(sid)["phase"], "AWAITING_VIDEO")

    def test_c4_stale_worker_fenced_from_overwriting_session_after_lease_loss(self):
        ed_id = self._create_educator("C4FENCE")
        sid = self._create_session(ed_id, phase="PROCESSING_VIDEO")

        claim_a = claim_job_lease(
            session_id=sid,
            task_type="INITIAL",
            lease_owner="worker_A_stale",
        )
        self.assertTrue(claim_a["acquired"])
        job_a = claim_a["job_id"]

        # Simulate Worker A hanging past its lease while the session moves on and certifies
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE processing_jobs "
                    "SET lease_expires_at = CURRENT_TIMESTAMP - interval '10 seconds' "
                    "WHERE id = %s",
                    (job_a,),
                )
                cur.execute(
                    "UPDATE evaluation_sessions SET phase = 'CERTIFIED' WHERE id = %s",
                    (sid,),
                )
            conn.commit()

        # Stale Worker A wakes up and attempts both _db_write and _db_error -> BOTH must be fenced!
        with self.assertRaises(StaleJobLeaseError):
            worker_task._db_write(
                sid,
                "FOLLOW_UP",
                1,
                [{"type": "stale_overwrite"}],
                {},
                job_id=job_a,
                lease_owner="worker_A_stale",
            )

        with self.assertRaises(StaleJobLeaseError):
            worker_task._db_error(
                sid,
                reason="timeout",
                detail="stale failure",
                task_type="INITIAL",
                job_id=job_a,
                lease_owner="worker_A_stale",
            )

        # Session must remain CERTIFIED with its original conversation intact
        after = self._fetch_session(sid)
        self.assertEqual(after["phase"], "CERTIFIED")
        self.assertNotEqual(safe_json(after["conversation"], []), [{"type": "stale_overwrite"}])

    def test_c4_expired_lease_recovery_requeues_once_then_marks_failed(self):
        ed_id = self._create_educator("C4REC")
        sid = self._create_session(ed_id, phase="PROCESSING_VIDEO")

        claim = claim_job_lease(
            session_id=sid,
            task_type="INITIAL",
            lease_owner="crashed_worker",
        )
        job_id = claim["job_id"]

        with tempfile.TemporaryDirectory() as tmp_retained_dir:
            with open(os.path.join(tmp_retained_dir, f"{sid}.mp4"), "wb") as vf:
                vf.write(b"retained-bytes")

            # Expire attempt 1
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE processing_jobs SET lease_expires_at = CURRENT_TIMESTAMP - interval '5 seconds' "
                        "WHERE id = %s",
                        (job_id,),
                    )
                conn.commit()

            requeued = []
            actions_1 = recover_expired_leases(
                sid,
                dispatch_fn=lambda **kw: requeued.append(kw),
                retained_video_dir=tmp_retained_dir,
            )
            self.assertEqual(len(actions_1), 1)
            self.assertEqual(actions_1[0]["action"], "requeued")
            self.assertEqual(actions_1[0]["attempt"], 2)
            self.assertEqual(len(requeued), 1)
            self.assertTrue(has_active_job_lease(sid))

            # Expire attempt 2 -> exceeds max_recoveries (1), must transition to FAILED so UI unlocks
            with get_conn() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE processing_jobs SET lease_expires_at = CURRENT_TIMESTAMP - interval '5 seconds' "
                        "WHERE id = %s",
                        (job_id,),
                    )
                conn.commit()

            actions_2 = recover_expired_leases(
                sid,
                dispatch_fn=lambda **kw: requeued.append(kw),
                retained_video_dir=tmp_retained_dir,
            )
            self.assertEqual(len(actions_2), 1)
            self.assertEqual(actions_2[0]["action"], "expired_failed")
            self.assertFalse(has_active_job_lease(sid))


class TestC5FallbackWarningAndSystemNote(unittest.TestCase):
    """Bug C5: Admin queue checked `summary` instead of `system_note` and hid `system_note` & `last_error`."""

    def test_c5_session_item_surfaces_fallback_model_and_system_note(self):
        # Case 1: 8/8/8 escalated solely because fallback model was used (note lives in system_note!)
        fallback_session = {
            "id": "FB_SES_01",
            "educator_id": "EMP-501",
            "educator_name": "Fallback Educator",
            "phase": "ESCALATED",
            "created_at": datetime.now(timezone.utc),
            "state_data": {},
            "flags": [],
            "conversation": [
                {
                    "type": "round_decision",
                    "round": 1,
                    "decision": "ESCALATED",
                    "summary": "Clear classroom teaching response.",
                    "system_note": "Fallback AI model used. Master Trainer verification required to confirm scores.",
                    "scores": {
                        "pedagogy_score": 8,
                        "tech_accuracy_score": 8,
                        "communication_score": 8,
                    },
                    "_used_model": FAILSAFE_MODEL,
                    "_low_confidence": True,
                }
            ],
        }
        item_fb = admin_ui._session_item(fallback_session)
        self.assertIn("Scored by the fallback model", item_fb["summary"])

        # Case 2: Low pillar score + earlier step used fallback model -> surfaces BOTH warning and system_note
        mixed_session = {
            "id": "FB_SES_02",
            "educator_id": "EMP-502",
            "educator_name": "Mixed Educator",
            "phase": "ESCALATED",
            "created_at": datetime.now(timezone.utc),
            "state_data": {},
            "flags": [],
            "conversation": [
                {
                    "type": "answer_eval",
                    "round": 1,
                    "index": 1,
                    "quality": "INSUFFICIENT",
                    "score": 4,
                    "assessment": "Missed core battery concept.",
                    "_used_model": FAILSAFE_MODEL,
                    "_low_confidence": True,
                },
                {
                    "type": "round_decision",
                    "round": 1,
                    "decision": "ESCALATED",
                    "summary": "Needs technical coaching.",
                    "system_note": "Critical failure in one or more core pillars [P:7, T:4, C:8]. Requires 1-on-1 coaching.",
                    "scores": {
                        "pedagogy_score": 7,
                        "tech_accuracy_score": 4,
                        "communication_score": 8,
                    },
                    "_used_model": "gemini-3.8-flash",
                },
            ],
        }
        item_mixed = admin_ui._session_item(mixed_session)
        self.assertIn("Scored by the fallback model", item_mixed["summary"])
        self.assertIn("Critical failure in one or more core pillars", item_mixed["summary"])

    def test_c5_admin_assessment_view_renders_system_note_last_error_and_fallback_warning(self):
        def _render_detail():
            from core.config import FAILSAFE_MODEL as _FS
            from ui.admin import _render_assessment

            _render_assessment(
                [
                    {
                        "type": "answer_eval",
                        "round": 1,
                        "index": 1,
                        "quality": "SATISFACTORY",
                        "score": 8,
                        "assessment": "Good follow-up.",
                        "_low_confidence": True,
                    },
                    {
                        "type": "round_decision",
                        "round": 1,
                        "decision": "ESCALATED",
                        "summary": "Solid educator overall.",
                        "system_note": "Fallback AI model used. Master Trainer verification required to confirm scores.",
                        "scores": {
                            "pedagogy_score": 8,
                            "tech_accuracy_score": 8,
                            "communication_score": 8,
                        },
                        "_used_model": _FS,
                    },
                ],
                state_data={
                    "last_error": {
                        "reason": "upstream_unavailable",
                        "detail": "503 model overloaded",
                        "task_type": "FOLLOW_UP",
                        "attempt": 2,
                        "at": "2026-12-24T05:00:00+00:00",
                    }
                },
            )

        at = AppTest.from_function(_render_detail).run(timeout=10)
        self.assertFalse(at.exception)
        warning_texts = " | ".join(w.value for w in at.warning)
        error_texts = " | ".join(e.value for e in at.error)
        self.assertIn("Scored by the fallback AI model", warning_texts)
        self.assertIn(
            "Fallback AI model used. Master Trainer verification required to confirm scores.",
            warning_texts,
        )
        self.assertIn("upstream_unavailable", error_texts)
        self.assertIn("FOLLOW_UP", error_texts)
        self.assertIn("503 model overloaded", error_texts)


if __name__ == "__main__":
    unittest.main()
