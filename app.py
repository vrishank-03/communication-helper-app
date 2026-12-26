# app.py
"""
Streamlit entry-point.
Handles page routing using URL parameters to separate the Educator Portal and Admin Dashboard.
"""

import json
import time

import streamlit as st

from core.config import (
    LMS_PORTAL_URL,
    UI_EXPIRED_LEASE_GRACE_SECONDS,
    UI_LONG_RUNNING_NOTICE_SECONDS,
    UI_POLL_INTERVAL_SECONDS,
    WEEKLY_EVAL_LIMIT,
    logger,
)
from core.database import SchemaVersionError, verify_db_schema
from core.models import SESSION_DEFAULTS
from services.auth import find_active_session, get_weekly_evaluations
from services.educator_auth import (
    EducatorAuthError,
    authenticate_local_dev_educator,
    exchange_lms_sso_token,
    get_educator_auth_mode,
    logout_educator_session,
    validate_educator_session,
)
from services.jobs import (
    ActiveJobLeaseError,
    enqueue_retry_submission,
    get_active_job,
    has_active_job_lease,
    infer_task_type,
    recover_expired_leases,
)
from services.media import MediaValidationError
from services.scenario import generate_scenario
from services.session import create_session, hydrate_from_row, reset_session, sync_from_db
from services.submission import revert_submission, submit_video
from ui.admin import render_admin_dashboard
from ui.conversation import render_conversation
from ui.flag_system import render_flag_system
from ui.styles import inject_styles
from worker.task import process_video_submission


_AUTH_NOTICE_KEY = "_educator_auth_notice"
_SESSION_LOST_MSG = (
    "Your educator session has expired or been revoked. "
    "Please open the evaluation again from the OLL LMS Teacher Portal."
)


def _return_to_portal_home():
    """Detach from a finished/held session so the educator can return to the portal start screen."""
    ed_id = st.session_state.get("educator_id")
    ed_name = st.session_state.get("educator_name")
    ed_email = st.session_state.get("educator_email")
    token = st.session_state.get("educator_session_token")
    reset_session()
    st.session_state.educator_id = ed_id
    st.session_state.educator_name = ed_name
    st.session_state.educator_email = ed_email
    st.session_state.educator_session_token = token
    st.session_state.phase = "NOT_STARTED" if (ed_id and token) else "LOGIN"


def _client_meta() -> tuple[str | None, str | None]:
    """Best-effort client IP and User-Agent for auth_sessions auditing."""
    ip = ua = None
    try:
        ua = st.context.headers.get("User-Agent")
    except Exception:
        pass
    try:
        ip = st.context.ip_address
    except Exception:
        pass
    return ip, ua


def _sign_in_educator(result: dict) -> None:
    """Store a freshly minted educator session and hydrate any active evaluation."""
    previous = st.session_state.get("educator_session_token")
    if previous and previous != result["token"]:
        logout_educator_session(previous)
    educator = result["educator"]
    reset_session()
    st.session_state.educator_session_token = result["token"]
    st.session_state.educator_id = educator["id"]
    st.session_state.educator_name = educator["name"]
    st.session_state.educator_email = educator.get("email")
    active = find_active_session(educator["id"])
    if active:
        hydrate_from_row(active)
    else:
        st.session_state.phase = "NOT_STARTED"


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

# 1. LMS SSO handoff: consume ?sso_token= once, then strip it from the URL before rerunning
_sso_token = st.query_params.get("sso_token")
if _sso_token:
    del st.query_params["sso_token"]
    _ip, _ua = _client_meta()
    try:
        _result = exchange_lms_sso_token(_sso_token, ip=_ip, user_agent=_ua)
        _sign_in_educator(_result)
        st.session_state[_AUTH_NOTICE_KEY] = (
            "success",
            f"Signed in via OLL LMS as {_result['educator']['name']}.",
        )
    except EducatorAuthError as exc:
        st.session_state[_AUTH_NOTICE_KEY] = ("error", f"LMS sign-in failed: {exc}")
    except Exception:
        logger.exception("app - Unexpected LMS SSO handoff failure")
        st.session_state[_AUTH_NOTICE_KEY] = (
            "error",
            "LMS sign-in failed due to an unexpected server error. Please try again from the LMS.",
        )
    st.rerun()

# 2. Per-rerun session enforcement (expiry, revocation, suspension)
_edu_token = st.session_state.get("educator_session_token")
if _edu_token:
    _live = validate_educator_session(_edu_token)
    if _live is None:
        reset_session()
        st.session_state[_AUTH_NOTICE_KEY] = ("error", _SESSION_LOST_MSG)
    else:
        st.session_state.educator_id = _live["educator"]["id"]
        st.session_state.educator_name = _live["educator"]["name"]
        st.session_state.educator_email = _live["educator"].get("email")
elif st.session_state.get("educator_id") or st.session_state.phase != "LOGIN":
    reset_session()  # no authenticated session -> never trust UI identity state

st.sidebar.title("OLL Educator Portal")
if st.session_state.get("educator_session_token"):
    st.sidebar.caption(f"Signed in as **{st.session_state.educator_name}**")
    if st.sidebar.button("Logout", key="educator_logout_btn"):
        logout_educator_session(st.session_state.educator_session_token)
        reset_session()
        st.session_state[_AUTH_NOTICE_KEY] = ("info", "You have been signed out.")
        st.rerun()

st.title("Educator Evaluation Protocol")

_notice = st.session_state.pop(_AUTH_NOTICE_KEY, None)
if _notice:
    _kind, _msg = _notice
    {"success": st.success, "info": st.info}.get(_kind, st.error)(_msg)

if st.session_state.get("session_id") and st.session_state.phase not in {"LOGIN", "NOT_STARTED"}:
    sync_from_db()

phase = st.session_state.phase

if phase == "LOGIN":
    if get_educator_auth_mode() == "LMS_SSO":
        st.markdown("### Sign in through the OLL LMS")
        st.info(
            "Please open the Educator Evaluation from the **OLL LMS Teacher Portal** "
            "(top navigation bar). You will be signed in automatically."
        )
        st.link_button("Go to OLL LMS Teacher Portal", LMS_PORTAL_URL)
    else:
        st.markdown("### Educator Sign In (Local Development)")
        ident = st.text_input("Educator ID or Email", key="educator_login_identifier")
        if st.button("Sign In", key="educator_login_btn"):
            _ip, _ua = _client_meta()
            try:
                _sign_in_educator(
                    authenticate_local_dev_educator(ident, ip=_ip, user_agent=_ua)
                )
                st.rerun()
            except EducatorAuthError as exc:
                st.error(str(exc))
        st.caption(
            "Roster-only sign-in: educators must be pre-registered by an administrator. "
            "LMS handoff links (`?sso_token=...`) are also supported."
        )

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
        except MediaValidationError as exc:
            st.error(str(exc))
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

    @st.fragment(run_every=UI_POLL_INTERVAL_SECONDS)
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
            if elapsed_seconds > UI_LONG_RUNNING_NOTICE_SECONDS:
                st.caption(
                    "Evaluation worker is still actively processing your video. "
                    "Reset stays locked until the active worker lease finishes."
                )
        elif elapsed_seconds > UI_EXPIRED_LEASE_GRACE_SECONDS:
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
