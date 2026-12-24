# app.py
"""
Streamlit entry-point.
Handles page routing using URL parameters to separate the Educator Portal and Admin Dashboard.
"""

import json
import time

import streamlit as st

from core.config import WEEKLY_EVAL_LIMIT
from core.database import SchemaVersionError, verify_db_schema
from core.models import SESSION_DEFAULTS
from services.auth import ensure_educator, find_active_session, get_weekly_evaluations
from services.jobs import (
    ActiveJobLeaseError,
    enqueue_retry_submission,
    get_active_job,
    has_active_job_lease,
    infer_task_type,
    recover_expired_leases,
)
from services.scenario import generate_scenario
from services.session import create_session, hydrate_from_row, reset_session, sync_from_db
from services.submission import revert_submission, submit_video
from ui.admin import render_admin_dashboard
from ui.conversation import render_conversation
from ui.flag_system import render_flag_system
from ui.styles import inject_styles
from worker.task import process_video_submission


def _return_to_portal_home():
    """Detach from a finished/held session so the educator can return to the portal start screen."""
    ed_id = st.session_state.get("educator_id")
    ed_name = st.session_state.get("educator_name")
    reset_session()
    st.session_state.educator_id = ed_id
    st.session_state.educator_name = ed_name
    st.session_state.phase = "NOT_STARTED" if ed_id else "LOGIN"


# ═════════════════════════════════════════════════════════════
# INITIALIZATION
# ═════════════════════════════════════════════════════════════
st.set_page_config(
    page_title="OLL Evaluation System",
    page_icon="assets/oll_favicon.png",  # Using your specific asset
    layout="wide",
)

try:
    verify_db_schema()
except SchemaVersionError as exc:
    st.error(f"**Database Schema Version Mismatch — Startup Blocked**\n\n{exc}")
    st.stop()

inject_styles()

for _key, _val in SESSION_DEFAULTS.items():
    if _key not in st.session_state:
        st.session_state[_key] = _val

# ═════════════════════════════════════════════════════════════
# ROUTING (Separate URL for Admin)
# ═════════════════════════════════════════════════════════════
# Access admin via: http://localhost:8501/?view=admin
query_params = st.query_params
is_admin_view = query_params.get("view") == "admin"

if is_admin_view:
    render_admin_dashboard()
    st.stop()

# ═════════════════════════════════════════════════════════════
# EDUCATOR PORTAL
# ═════════════════════════════════════════════════════════════
st.sidebar.title("OLL Educator Portal")
if st.sidebar.button("Logout"):
    reset_session()
    st.rerun()

st.title("Educator Evaluation Protocol")

if st.session_state.get("session_id") and st.session_state.phase not in {"LOGIN", "NOT_STARTED"}:
    sync_from_db()

phase = st.session_state.phase

if phase == "LOGIN":
    st.markdown("Please log in with your Educator ID to continue.")
    emp_id = st.text_input("Educator ID (e.g., EMP-104)").strip().upper()
    emp_name = st.text_input("Full Name").strip()

    if st.button("Authenticate"):
        if not emp_id or not emp_name:
            st.error("Both ID and Name are required.")
        else:
            ensure_educator(emp_id, emp_name)
            active = find_active_session(emp_id)

            st.session_state.educator_id = emp_id
            st.session_state.educator_name = emp_name

            if active:
                hydrate_from_row(active)
                st.success("Welcome back. Resuming your active session.")
                time.sleep(0.5)
                st.rerun()
            else:
                st.session_state.phase = "NOT_STARTED"
                st.rerun()

elif phase == "NOT_STARTED":
    st.markdown(
        f"Welcome, **{st.session_state.educator_name}**. "
        f"When you are ready, start the assessment to receive your scenario."
    )
    weekly_count = get_weekly_evaluations(st.session_state.educator_id)
    st.caption(f"Evaluations processed this week: {weekly_count}/{WEEKLY_EVAL_LIMIT}")

    if st.button("Start Assessment"):
        if weekly_count >= WEEKLY_EVAL_LIMIT:
            st.error(
                f"You have reached your limit of {WEEKLY_EVAL_LIMIT} evaluation attempts for this week."
            )
        else:
            with st.spinner("Generating a unique classroom scenario for you..."):
                scenario = generate_scenario()

            create_session(
                st.session_state.educator_id,
                st.session_state.educator_name,
                scenario,
            )
            st.rerun()

elif phase in ("AWAITING_VIDEO", "FOLLOW_UP"):
    render_conversation(include_internal=False)
    st.markdown("**Record a 1-3 minute video addressing the prompt above.**")

    live_lease = has_active_job_lease(st.session_state.session_id)
    if live_lease:
        st.info("A video submission is already being processed for this session.")

    upload_box = st.empty()
    with upload_box.container():
        uploaded = st.file_uploader(
            "Upload Video Response",
            type=["mp4", "mov", "webm"],
            key=f"vid_up_{st.session_state.round_number}_{st.session_state.active_q_index}",
        )
        submitted = st.button(
            "Submit Video",
            disabled=st.session_state.get("submission_in_progress", False) or live_lease,
        )

    if uploaded and submitted and not live_lease:
        st.session_state.submission_in_progress = True
        task_type = infer_task_type(
            st.session_state.conversation,
            st.session_state.get("state_data"),
            st.session_state.round_number,
        )
        job_id = None
        try:
            with st.spinner("Uploading and securely saving your video..."):
                tmp_path, job_id = submit_video(
                    uploaded,
                    st.session_state.session_id,
                    st.session_state.educator_id,
                    task_type,
                    st.session_state.conversation,
                    return_job=True,
                )

            upload_box.empty()
            st.session_state.phase = "PROCESSING_VIDEO"

            process_video_submission.delay(
                session_id=st.session_state.session_id,
                file_path=tmp_path,
                task_type=task_type,
                job_id=job_id,
            )
            st.success("Success. Your video is now being reviewed by the system.")
            time.sleep(0.5)
            st.rerun()

        except ActiveJobLeaseError as exc:
            st.warning(str(exc))
            sync_from_db(force=True)
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))
            sync_from_db(force=True)
        except Exception:
            revert_submission(st.session_state.session_id, cancel_job_id=job_id)
            st.error(
                "Network connection issue detected. Please click 'Submit Video' again. Your work is saved."
            )
            time.sleep(2)
            sync_from_db(force=True)
            st.rerun()
        finally:
            st.session_state.submission_in_progress = False

elif phase == "PROCESSING_VIDEO":
    st.info(
        "Your video has been submitted and is currently being evaluated. "
        "You may leave this page; your progress is saved."
    )
    render_conversation(include_internal=False)

    @st.fragment(run_every=3)
    def _poll():
        from core.database import get_conn as _gc

        sid = st.session_state.session_id
        if not sid:
            return

        # Automatically recover a crashed worker's expired lease (once) or clear dead leases
        recover_expired_leases(sid)

        with _gc() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT phase, conversation, state_data, "
                    "EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - updated_at)) "
                    "FROM evaluation_sessions WHERE id = %s",
                    (sid,),
                )
                row = cur.fetchone()
            active_job = get_active_job(sid, conn=conn)

        if not row:
            return

        if row[0] != "PROCESSING_VIDEO":
            st.session_state.phase = row[0]
            conv = row[1]
            if isinstance(conv, str):
                try:
                    conv = json.loads(conv)
                except Exception:
                    conv = []
            st.session_state.conversation = conv if isinstance(conv, list) else []

            sd = row[2]
            if isinstance(sd, str):
                try:
                    sd = json.loads(sd)
                except Exception:
                    sd = {}
            if not isinstance(sd, dict):
                sd = {}

            st.session_state.state_data = sd
            st.session_state.active_question = sd.get("active_question")
            st.session_state.active_q_index = int(sd.get("active_q_index", 0))
            st.rerun()

        elapsed_seconds = float(row[3] or 0)

        # Only allow resetting once NO active worker lease is running (fixes C4 360s vs 900s race)
        if active_job is not None:
            if elapsed_seconds > 180:
                st.caption(
                    "Evaluation worker is still actively processing your video. "
                    "Reset stays locked until the active worker lease finishes."
                )
        elif elapsed_seconds > 15:
            st.markdown("---")
            st.warning(
                "No active evaluation worker lease is running for this submission. "
                "The background job lease has expired; you may safely reset your submission and try again."
            )
            if st.button("Reset Submission and Try Again"):
                try:
                    revert_submission(sid)
                except ActiveJobLeaseError as exc:
                    st.warning(str(exc))
                sync_from_db(force=True)
                st.rerun()

    _poll()

elif phase == "CERTIFIED":
    st.success("Evaluation completed. You have passed the certification standard.")
    render_conversation(include_internal=False)
    render_flag_system()

elif phase == "ESCALATED":
    st.warning(
        "Evaluation concluded. Your session requires manual review by a Master Trainer to finalize certification."
    )
    render_conversation(include_internal=False)
    render_flag_system()

elif phase == "NOT_CERTIFIED":
    st.warning("Evaluation concluded. A Master Trainer has marked this session as not certified.")
    render_conversation(include_internal=False)
    render_flag_system()
    if st.button("Return to Portal"):
        _return_to_portal_home()
        st.rerun()

elif phase == "ESCALATED_PLAGIARISM":
    st.error("Security Hold: Integrity Violation Detected")
    st.markdown(
        "Your submission has been flagged for using a video file previously submitted by another user. "
        "This session is locked pending administrative review."
    )

elif phase == "ESCALATED_CONDUCT":
    st.error("Session Hold: Professional Conduct Review")
    st.markdown(
        "Your submission has been flagged by our automated moderation system for language or content "
        "that may violate our professional educator standards. A Master Trainer will review this session manually."
    )
    st.info("Transcript withheld pending review.")
    render_flag_system()
    if st.button("Return to Portal"):
        _return_to_portal_home()
        st.rerun()

elif phase == "REJECTED":
    st.error("Session Closed: Policy or Integrity Violation Confirmed")
    st.markdown(
        "A Master Trainer reviewed this session and confirmed a policy or integrity violation. "
        "This evaluation session has been permanently closed."
    )
    reviews = [
        e
        for e in (st.session_state.get("conversation") or [])
        if isinstance(e, dict) and e.get("type") == "admin_review"
    ]
    if reviews:
        render_conversation(reviews, include_internal=False)
    if st.button("Return to Portal"):
        _return_to_portal_home()
        st.rerun()

elif phase == "ERROR":
    st.error("Upstream Network Timeout: All AI models are temporarily overloaded.")
    st.markdown(
        "Your video is safely stored. You do not need to re-record it. "
        "Click below to re-queue your video for processing."
    )

    live_lease = has_active_job_lease(st.session_state.session_id)
    if live_lease:
        st.info("A retry job is already active for this session. Refreshing status...")

    col1, col2 = st.columns(2)
    with col1:
        if st.button("Retry Processing (Use same video)", disabled=live_lease):
            try:
                enqueue_retry_submission(st.session_state.session_id)
                sync_from_db(force=True)
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
            except Exception:
                st.error("Could not queue retry right now. Please try again in a moment.")
                sync_from_db(force=True)
    with col2:
        if st.button("Start Fresh (Upload new video)", disabled=live_lease):
            try:
                revert_submission(st.session_state.session_id)
                sync_from_db(force=True)
                st.rerun()
            except ActiveJobLeaseError as exc:
                st.warning(str(exc))
                sync_from_db(force=True)
