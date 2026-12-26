# ui/admin.py
"""
Admin dashboard - named administrator authentication, review queue, session records,
educator talent pool, deduplicated view auditing, and role-gated audit log viewer.
"""

from datetime import datetime, timedelta
import json
import os
import re

from psycopg2.extras import RealDictCursor
import streamlit as st

from core.config import (
    ADMIN_PENDING_PHASES,
    FAILSAFE_MODEL,
    LIMIT_WINDOW_DAYS,
    SECURITY_FLAG_REASON,
    SYSTEM_FLAG_REASONS,
)
from core.database import get_conn
from core.models import safe_json
from services.admin_auth import (
    AccountDisabledError,
    AdminAuthError,
    InvalidCredentialsError,
    authenticate_admin,
    can_review_sessions,
    can_view_audit_logs,
    create_auth_session,
    has_any_active_admin,
    logout_admin_session,
    validate_auth_session,
)
from services.audit import (
    list_audit_logs,
    list_distinct_audit_actions,
    record_admin_action,
)
from services.review import NOTE_REQUIRED, ReviewError, resolve_report, resolve_session
from services.storage import resolve_submission_media_path
from ui.conversation import render_conversation

# ── Labels ───────────────────────────────────────────────────

STATUS_LABELS = {
    "CERTIFIED": "Certified",
    "NOT_CERTIFIED": "Not certified",
    "ESCALATED": "Pending review",
    "ESCALATED_PLAGIARISM": "Security hold",
    "ESCALATED_CONDUCT": "Conduct hold",
    "REJECTED": "Integrity / conduct violation",
    "ERROR": "Processing error",
}
IN_PROGRESS = "In progress"

ROLE_BADGE_COLORS = {
    "SUPERADMIN": "violet",
    "SENIOR_REVIEWER": "blue",
    "REVIEWER": "green",
    "CONTENT_EDITOR": "orange",
}

PILLARS = (
    ("Pedagogy", "pedagogy"),
    ("Technical accuracy", "tech_accuracy"),
    ("Communication", "communication"),
)

# Review queue categories, in priority order
QUEUE_KINDS = {
    "conduct": {
        "title": "Conduct holds",
        "badge": ("Conduct hold", "red"),
        "help": "Automated moderation flagged language or content that may violate professional educator standards. Review the evidence and record a decision note.",
        "actions": [
            ("CONDUCT_CLEARED", "Clear hold and allow resubmission", "secondary"),
            ("CONDUCT_CONFIRMED", "Confirm violation and reject session", "primary"),
        ],
    },
    "hold": {
        "title": "Security holds",
        "badge": ("Security hold", "red"),
        "help": "A submitted video matches a file from another educator. The session stays locked until resolved.",
        "actions": [
            ("HOLD_CLEARED", "Clear hold and allow resubmission", "secondary"),
            ("VIOLATION_CONFIRMED", "Confirm violation and close session", "primary"),
        ],
    },
    "report": {
        "title": "Educator reports",
        "badge": ("Educator report", "orange"),
        "help": "Educators who have disputed their evaluation result.",
    },
    "review": {
        "title": "Pending reviews",
        "badge": ("Pending review", "blue"),
        "help": "Sessions that did not reach the automatic certification threshold and need a final decision.",
        "actions": [
            ("NOT_CERTIFIED", "Mark as not certified", "secondary"),
            ("CERTIFIED", "Certify educator", "primary"),
        ],
    },
    "error": {
        "title": "Processing errors",
        "badge": ("Processing error", "gray"),
        "help": "The evaluation worker failed. Reopen the session so the educator can resubmit.",
        "actions": [("REOPENED", "Reopen for resubmission", "primary")],
    },
}
_PHASE_TO_KIND = {
    "ESCALATED_CONDUCT": "conduct",
    "ESCALATED_PLAGIARISM": "hold",
    "ESCALATED": "review",
    "ERROR": "error",
}

ACTION_LABELS = {
    "CERTIFIED": "Certified",
    "NOT_CERTIFIED": "Not certified",
    "HOLD_CLEARED": "Hold cleared",
    "VIOLATION_CONFIRMED": "Violation confirmed",
    "CONDUCT_CLEARED": "Conduct hold cleared",
    "CONDUCT_CONFIRMED": "Conduct violation confirmed",
    "REOPENED": "Reopened for resubmission",
}
ACTION_NOTICES = {
    "CERTIFIED": "Session {sid} certified.",
    "NOT_CERTIFIED": "Session {sid} marked as not certified.",
    "HOLD_CLEARED": "Hold cleared for session {sid}. The educator can now resubmit.",
    "VIOLATION_CONFIRMED": "Violation confirmed. Session {sid} has been closed.",
    "CONDUCT_CLEARED": "Conduct hold cleared for session {sid}. The educator can now resubmit.",
    "CONDUCT_CONFIRMED": "Conduct violation confirmed. Session {sid} has been rejected.",
    "REOPENED": "Session {sid} reopened for resubmission.",
}

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-", re.I)
_SOURCE_RE = re.compile(r"Educator (\S+) in session (\S+)")


# ── Formatting helpers ───────────────────────────────────────

def _short_id(sid):
    sid = str(sid or "")
    return sid[:8] if _UUID_RE.match(sid) else sid


def _status(phase):
    return STATUS_LABELS.get(phase, IN_PROGRESS)


def _badge(label, color):
    return f":{color}-badge[{label}]"


def _role_badge(role: str) -> str:
    clean_role = str(role or "REVIEWER").upper()
    color = ROLE_BADGE_COLORS.get(clean_role, "gray")
    return _badge(clean_role, color)


def _fmt_dt(value):
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone()
        return value.strftime("%d %b %Y, %H:%M")
    return str(value)[:16] if value else "-"


def _fmt_iso(value):
    try:
        return datetime.fromisoformat(str(value)).astimezone().strftime("%d %b %Y, %H:%M")
    except (TypeError, ValueError):
        return "-"


def _educator(record):
    ed_id = record.get("educator_id") or "Unknown"
    name = (record.get("educator_name") or "").strip()
    return f"{name} ({ed_id})" if name and name.lower() != ed_id.lower() else ed_id


def _score(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _latest_scores(conv):
    for entry in reversed(conv):
        if isinstance(entry, dict) and entry.get("type") in ("round_decision", "video_eval"):
            scores = entry.get("scores") or {}
            if any(_score(scores.get(f"{key}_score")) is not None for _, key in PILLARS):
                return scores
    return {}


def _last(conv, etype):
    return next(
        (e for e in reversed(conv) if isinstance(e, dict) and e.get("type") == etype),
        None,
    )


def _scores_line(conv):
    scores = _latest_scores(conv)
    parts = [
        f"{label} {_score(scores.get(f'{key}_score'))}/10"
        for label, key in PILLARS
        if _score(scores.get(f"{key}_score")) is not None
    ]
    return ", ".join(parts) or "No scores recorded"


def _used_fallback_model(conv) -> bool:
    """Return True if any evaluation step or round decision relied on the fallback AI model."""
    for entry in conv or []:
        if not isinstance(entry, dict):
            continue
        etype = entry.get("type")
        if etype == "round_decision":
            if entry.get("_low_confidence") or entry.get("_used_model") == FAILSAFE_MODEL:
                return True
            note_blob = f"{entry.get('system_note') or ''} {entry.get('summary') or ''}".lower()
            if "fallback ai model" in note_blob:
                return True
        elif etype == "video_eval":
            scores = entry.get("scores") or {}
            if isinstance(scores, dict) and (
                scores.get("_low_confidence")
                or scores.get("_used_model") == FAILSAFE_MODEL
                or scores.get("_transcription_model") == FAILSAFE_MODEL
            ):
                return True
        elif etype == "answer_eval":
            if entry.get("_low_confidence") or entry.get("_used_model") == FAILSAFE_MODEL:
                return True
    return False


def _conduct_summary(conv) -> str:
    flag = _last(conv, "conduct_flag")
    if not flag:
        return "Automated moderation flagged this submission for professional conduct review."
    severity = str(flag.get("severity") or "FLAGGED").upper()
    cats = [str(c) for c in (flag.get("categories") or []) if c]
    rationale = (flag.get("rationale") or "").strip()
    cat_part = f" ({', '.join(cats)})" if cats else ""
    base = f"Conduct severity: {severity}{cat_part}"
    return f"{base} — {rationale}" if rationale else f"{base}."


def _error_summary(state_data: dict) -> str:
    last_error = (state_data or {}).get("last_error")
    if not isinstance(last_error, dict) or not last_error.get("reason"):
        return "Evaluation failed while processing the latest video."
    reason = str(last_error.get("reason")).replace("_", " ")
    attempt = last_error.get("attempt")
    task_type = last_error.get("task_type")
    detail = (last_error.get("detail") or "").strip()
    meta_parts = [reason]
    if task_type:
        meta_parts.append(str(task_type).lower())
    if attempt:
        meta_parts.append(f"attempt {attempt}")
    prefix = f"Evaluation failed ({', '.join(meta_parts)})"
    return f"{prefix}: {detail[:120]}" if detail else f"{prefix}."


# ── Named Admin Authentication & Session Lifecycle ───────────

def _clear_admin_session_state() -> None:
    st.session_state.pop("admin_session_token", None)
    st.session_state.pop("admin_auth_session_id", None)
    st.session_state.pop("admin_user", None)
    st.session_state.pop("_audited_session_views", None)


def _get_authenticated_admin() -> dict | None:
    """
    Validate the current `admin_session_token` in `st.session_state` against PostgreSQL.
    Clears stale state immediately if the session expired, was revoked, or the admin was disabled.
    """
    raw_token = st.session_state.get("admin_session_token")
    if not raw_token:
        return None

    validated = validate_auth_session(raw_token, expected_subject_type="ADMIN")
    if not validated or not validated.get("admin"):
        _clear_admin_session_state()
        st.session_state["admin_login_error"] = (
            "Your administrator session has expired or been revoked. Please sign in again."
        )
        return None

    admin = validated["admin"]
    st.session_state["admin_user"] = admin
    st.session_state["admin_auth_session_id"] = validated["session_id"]
    return admin


def _handle_admin_login() -> None:
    email = (st.session_state.get("admin_email_input") or "").strip()
    password = st.session_state.get("admin_pw_input") or ""
    st.session_state["admin_pw_input"] = ""

    if not email or not password:
        st.session_state["admin_login_error"] = "Both email and password are required."
        return

    try:
        admin = authenticate_admin(email, password)
        sess = create_auth_session(
            subject_type="ADMIN",
            subject_id=admin["id"],
        )
    except (InvalidCredentialsError, AccountDisabledError) as exc:
        _clear_admin_session_state()
        st.session_state["admin_login_error"] = str(exc)
        return
    except AdminAuthError as exc:
        _clear_admin_session_state()
        st.session_state["admin_login_error"] = str(exc)
        return

    st.session_state["admin_session_token"] = sess["token"]
    st.session_state["admin_auth_session_id"] = sess["id"]
    st.session_state["admin_user"] = admin
    st.session_state["_audited_session_views"] = set()
    st.session_state.pop("admin_login_error", None)


def _handle_admin_logout() -> None:
    raw_token = st.session_state.get("admin_session_token")
    current_admin = st.session_state.get("admin_user")
    logout_admin_session(raw_token, admin=current_admin)
    _clear_admin_session_state()
    st.session_state.pop("admin_login_error", None)


def _record_session_view_once(
    session_record: dict,
    admin: dict | None,
    *,
    source: str = "detail",
) -> bool:
    """
    Record `SESSION_VIEWED` once per `(auth_session_or_admin, evaluation_session_id)`
    in `st.session_state` so Streamlit reruns do not spam duplicate audit rows.
    """
    if not isinstance(session_record, dict) or not session_record.get("id"):
        return False
    if not isinstance(admin, dict) or not admin.get("id"):
        return False

    eval_sid = str(session_record["id"])
    scope_id = str(st.session_state.get("admin_auth_session_id") or admin["id"])
    dedup_key = f"{scope_id}:{eval_sid}"

    viewed = st.session_state.get("_audited_session_views")
    if not isinstance(viewed, set):
        viewed = set(viewed) if isinstance(viewed, (list, tuple)) else set()

    if dedup_key in viewed:
        st.session_state["_audited_session_views"] = viewed
        return False

    record_admin_action(
        action="SESSION_VIEWED",
        admin_id=str(admin["id"]),
        admin_email=admin.get("email"),
        target_type="evaluation_session",
        target_id=eval_sid,
        before_state=None,
        after_state={
            "phase": session_record.get("phase"),
            "educator_id": session_record.get("educator_id"),
            "source": source,
        },
        reason=f"Viewed session detail ({source})",
    )
    viewed.add(dedup_key)
    st.session_state["_audited_session_views"] = viewed
    return True


# ── Data ─────────────────────────────────────────────────────

def _load_admin_data():
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT s.id, s.educator_id, e.name AS educator_name, s.phase, "
                "s.conversation, s.state_data, s.created_at, s.updated_at "
                "FROM evaluation_sessions s "
                "LEFT JOIN educators e ON e.id = s.educator_id "
                "ORDER BY s.created_at DESC"
            )
            sessions = [dict(r) for r in cur.fetchall()]

            cur.execute(
                "SELECT f.id, f.session_id, f.educator_id, e.name AS educator_name, "
                "f.reason, f.details, f.screenshot_1, f.screenshot_2, "
                "f.status, f.resolution_note, f.resolution_action, f.resolved_by, "
                "f.created_at, f.resolved_at "
                "FROM evaluation_flags f "
                "LEFT JOIN educators e ON e.id = f.educator_id "
                "ORDER BY f.created_at DESC"
            )
            flags = [dict(r) for r in cur.fetchall()]

            cur.execute(
                "SELECT sub.id, sub.session_id, sub.task_type, sub.file_sha256, "
                "sub.media_object_id, sub.created_at, "
                "mo.storage_backend, mo.bucket, mo.object_key, mo.content_type, "
                "mo.duration_seconds, mo.status AS media_status "
                "FROM submissions sub "
                "LEFT JOIN media_objects mo ON mo.id = sub.media_object_id "
                "ORDER BY sub.created_at DESC"
            )
            submission_rows = [dict(r) for r in cur.fetchall()]

    flags_by_session = {}
    for f in flags:
        flags_by_session.setdefault(f["session_id"], []).append(f)

    submissions_by_session = {}
    for sub in submission_rows:
        submissions_by_session.setdefault(sub["session_id"], []).append(sub)

    for s in sessions:
        conv = safe_json(s.get("conversation"), [])
        s["conversation"] = conv if isinstance(conv, list) else []
        sd = safe_json(s.get("state_data"), {})
        s["state_data"] = sd if isinstance(sd, dict) else {}
        s["flags"] = flags_by_session.get(s["id"], [])
        s["submissions"] = submissions_by_session.get(s["id"], [])

    return sessions, flags


def _session_item(s):
    kind = _PHASE_TO_KIND[s["phase"]]
    if kind == "conduct":
        summary = _conduct_summary(s["conversation"])
    elif kind == "hold":
        flag = next(
            (f for f in s["flags"] if f["reason"] == SECURITY_FLAG_REASON), None
        )
        match = _SOURCE_RE.search((flag or {}).get("details") or "")
        stage = "follow-up" if s["state_data"].get("active_question") else "initial"
        summary = (
            f"The {stage} video matches a file submitted by educator {match.group(1)} "
            f"(session {_short_id(match.group(2))})."
            if match
            else f"The {stage} video matches a file submitted by another educator."
        )
    elif kind == "review":
        summary = _scores_line(s["conversation"])
        decision = _last(s["conversation"], "round_decision") or {}
        system_note = (decision.get("system_note") or "").strip()
        fallback_used = _used_fallback_model(s["conversation"])
        if fallback_used:
            summary += ". Scored by the fallback model"
        if system_note and "fallback ai model" not in system_note.lower():
            summary += f" · {system_note}"
    else:
        summary = _error_summary(s["state_data"])

    return {
        "kind": kind,
        "key": f"{kind}_{s['id']}",
        "session": s,
        "record": s,
        "when": f"Started {_fmt_dt(s.get('created_at'))}",
        "summary": summary,
    }


def _build_queue(sessions, flags):
    by_id = {s["id"]: s for s in sessions}
    latest_for_educator = {}
    for s in sessions:  # newest first
        latest_for_educator.setdefault(s.get("educator_id"), s["id"])

    queue = {kind: [] for kind in QUEUE_KINDS}
    for s in sessions:
        if s["phase"] not in ADMIN_PENDING_PHASES:
            continue
        # A failed session is only actionable if the educator has not started a newer one.
        if s["phase"] == "ERROR" and latest_for_educator.get(s.get("educator_id")) != s["id"]:
            continue
        item = _session_item(s)
        queue[item["kind"]].append(item)

    for f in flags:
        if f["status"] != "OPEN" or f["reason"] in SYSTEM_FLAG_REASONS:
            continue
        queue["report"].append(
            {
                "kind": "report",
                "key": f"report_{f['id']}",
                "flag": f,
                "session": by_id.get(f["session_id"]),
                "record": f,
                "when": f"Reported {_fmt_dt(f.get('created_at'))}",
                "summary": f["reason"],
            }
        )
    return queue


# ── Actions ──────────────────────────────────────────────────

def _apply(fn, notice):
    try:
        fn()
    except (ReviewError, AdminAuthError) as exc:
        st.error(str(exc))
        return
    st.session_state["admin_notice"] = notice
    st.rerun()


def _render_resolution(item, admin: dict):
    st.markdown("**Resolution**")
    if not can_review_sessions(admin):
        st.info(
            f"Your role (`{admin.get('role')}`) has read-only access and cannot resolve review items."
        )
        return

    kind = item["kind"]
    note = st.text_area(
        "Note to educator",
        key=f"note_{item['key']}",
        placeholder="Explain the decision. This note is shown to the educator.",
        height=90,
    )

    if kind == "report":
        if st.button("Mark report as resolved", key=f"act_{item['key']}", type="primary"):
            _apply(
                lambda: resolve_report(item["flag"]["id"], note, admin=admin),
                "Report resolved.",
            )
        return

    actions = QUEUE_KINDS[kind]["actions"]
    if all(action in NOTE_REQUIRED for action, _, _ in actions):
        st.caption("An explanatory note is required for any decision on this hold.")
    elif any(action in NOTE_REQUIRED for action, _, _ in actions):
        st.caption("A note is required when the outcome is negative for the educator.")

    sid = item["session"]["id"]
    cols = st.columns(len(actions))
    for col, (action, label, btn_type) in zip(cols, actions):
        if col.button(label, key=f"act_{action}_{item['key']}", type=btn_type, width="stretch"):
            _apply(
                lambda a=action: resolve_session(sid, a, note, admin=admin),
                ACTION_NOTICES[action].format(sid=_short_id(sid)),
            )


# ── Session detail ───────────────────────────────────────────

def _render_assessment(conv, state_data=None):
    sd = state_data if isinstance(state_data, dict) else {}
    last_error = sd.get("last_error")
    if isinstance(last_error, dict) and last_error.get("reason"):
        st.markdown("**Latest processing error**")
        err_meta = [f"Reason: `{last_error.get('reason')}`"]
        if last_error.get("task_type"):
            err_meta.append(f"Stage: `{last_error.get('task_type')}`")
        if last_error.get("attempt"):
            err_meta.append(f"Attempt: `{last_error.get('attempt')}`")
        if last_error.get("at"):
            err_meta.append(f"Recorded: {_fmt_iso(last_error.get('at'))}")
        err_text = "  ·  ".join(err_meta)
        if last_error.get("detail"):
            err_text += f"\n\n{last_error.get('detail')}"
        st.error(err_text)

    conduct_flags = [
        e for e in conv if isinstance(e, dict) and e.get("type") == "conduct_flag"
    ]
    if conduct_flags:
        st.markdown("**Conduct moderation flags**")
        for cf in conduct_flags:
            sev = str(cf.get("severity") or "FLAGGED").upper()
            cats = [str(c) for c in (cf.get("categories") or []) if c]
            cat_str = f" ({', '.join(cats)})" if cats else ""
            rat = (cf.get("rationale") or "").strip()
            msg = f"**Severity: {sev}{cat_str}**" + (f"\n\n{rat}" if rat else "")
            with st.container(border=True):
                st.error(msg)
                ev_raw = cf.get("evidence")
                ev_list = (
                    [ev_raw.strip()]
                    if isinstance(ev_raw, str) and ev_raw.strip()
                    else [str(x).strip() for x in (ev_raw or []) if str(x).strip()]
                )
                if ev_list:
                    st.caption("Verbatim evidence excerpts:")
                    for excerpt in ev_list:
                        st.code(excerpt, language=None)

    if _used_fallback_model(conv):
        st.warning(
            "Scored by the fallback AI model during evaluation. "
            "Verify the transcripts and pillar scores before certifying."
        )

    scores = _latest_scores(conv)
    if not scores:
        st.info("No evaluation scores have been recorded for this session yet.")
    else:
        cols = st.columns(3)
        for col, (label, key) in zip(cols, PILLARS):
            value = _score(scores.get(f"{key}_score"))
            with col:
                st.metric(label, f"{value}/10" if value is not None else "-", border=True)
                if scores.get(f"{key}_reasoning"):
                    st.caption(scores[f"{key}_reasoning"])

    decision = _last(conv, "round_decision")
    if decision:
        sys_note = (decision.get("system_note") or "").strip()
        if sys_note:
            st.markdown("**System note**")
            st.warning(sys_note)
        if decision.get("summary"):
            st.markdown("**Outcome summary**")
            st.write(decision["summary"])
        if decision.get("improvement_areas"):
            st.markdown("**Improvement areas**")
            st.write(decision["improvement_areas"])
        if decision.get("_used_model"):
            st.caption(f"Round decision model: `{decision['_used_model']}`")

    video = _last(conv, "video_eval")
    if video:
        v = video.get("scores") or {}
        content = str(v.get("content_type") or "-").replace("_", " ").capitalize()
        st.markdown("**Initial video**")
        st.caption(
            f"{v.get('word_count', 0)} words  ·  {v.get('duration_seconds', 0)} seconds  ·  "
            f"{v.get('wpm', 0)} words per minute  ·  Content: {content}"
        )
        if v.get("_auto_gated"):
            st.warning(
                f"Automatically gated: {v.get('_gate_reason') or 'content did not meet minimum criteria.'}"
            )
        if v.get("_low_confidence"):
            st.warning("Initial video scored by the fallback model. Verify the scores before relying on them.")

    answers = [e for e in conv if isinstance(e, dict) and e.get("type") == "answer_eval"]
    if answers:
        st.markdown("**Follow-up responses**")
        for a in answers:
            quality = "Satisfactory" if a.get("quality") == "SATISFACTORY" else "Insufficient"
            flags_list = []
            if a.get("_auto_gated"):
                flags_list.append("automatically gated")
            if a.get("_low_confidence"):
                flags_list.append("scored by fallback model")
            flag_suffix = f" ({', '.join(flags_list)})" if flags_list else ""
            st.markdown(
                f"- Follow-up {a.get('index', '')}: **{quality}**, "
                f"{a.get('score', '-')}/10{flag_suffix}. {a.get('assessment', '')}"
            )

    reviews = [e for e in conv if isinstance(e, dict) and e.get("type") == "admin_review"]
    if reviews:
        st.markdown("**Review history**")
        for r in reviews:
            reviewer = r.get("reviewer_name") or r.get("resolved_by")
            by_str = f" by {reviewer}" if reviewer else ""
            note = f": {r['note']}" if r.get("note") else ""
            st.markdown(
                f"- {_fmt_iso(r.get('reviewed_at'))}  ·  "
                f"**{ACTION_LABELS.get(r.get('action'), r.get('action'))}**{by_str}{note}"
            )


def _render_report(flag):
    with st.container(border=True):
        status = "Resolved" if flag.get("status") == "RESOLVED" else "Open"
        st.markdown(f"**{flag.get('reason')}**  \n{flag.get('details') or 'No details provided.'}")
        meta = f"{status}  ·  Reported {_fmt_dt(flag.get('created_at'))}"
        if flag.get("resolved_by"):
            meta += f"  ·  Resolved by {flag['resolved_by']}"
        st.caption(meta)
        if flag.get("resolution_note"):
            st.caption(f"Resolution: {flag['resolution_note']}")
        shots = [
            p
            for p in (flag.get("screenshot_1"), flag.get("screenshot_2"))
            if p and os.path.exists(p)
        ]
        if shots:
            st.image(shots, width=320)


def _resolve_session_playback_sources(s: dict) -> list[dict]:
    """
    Resolve retained video playback sources (local paths or S3/R2 presigned URLs)
    for a session via `services.storage.resolve_submission_media_path`, including
    clean fallback for legacy `file_path` / `RETAINED_VIDEO_DIR` rows.
    """
    resolved: list[dict] = []
    seen_sources: set[str] = set()

    for sub in (s.get("submissions") or []):
        if not isinstance(sub, dict):
            continue
        src = resolve_submission_media_path(sub)
        if src is None:
            continue
        src_key = str(src)
        if src_key in seen_sources:
            continue
        seen_sources.add(src_key)
        resolved.append(
            {
                "task_type": sub.get("task_type") or "VIDEO",
                "source": src,
                "duration_seconds": sub.get("duration_seconds"),
            }
        )

    if not resolved:
        fallback_src = resolve_submission_media_path(
            {
                "session_id": s.get("id"),
                "file_path": s.get("file_path"),
                "media_object_id": s.get("media_object_id"),
            }
        )
        if fallback_src is not None:
            resolved.append(
                {
                    "task_type": "RETAINED",
                    "source": fallback_src,
                    "duration_seconds": None,
                }
            )

    return resolved


def _render_session_detail(s, admin: dict | None = None, *, view_source: str = "detail"):
    _record_session_view_once(s, admin, source=view_source)

    conv = s["conversation"]
    st.caption(
        f"Session {s['id']}  ·  Started {_fmt_dt(s.get('created_at'))}  ·  "
        f"Status: {_status(s['phase'])}"
    )
    reports = [f for f in s["flags"] if f["reason"] not in SYSTEM_FLAG_REASONS]
    playback_items = _resolve_session_playback_sources(s)

    tab_assess, tab_conv, tab_reports = st.tabs(
        ["Assessment", "Conversation", f"Reports ({len(reports)})"]
    )
    with tab_assess:
        if playback_items:
            with st.expander(
                "Retained video playback",
                expanded=s.get("phase") in ADMIN_PENDING_PHASES,
            ):
                for idx, item in enumerate(playback_items, start=1):
                    label = str(item["task_type"]).replace("_", " ").title()
                    dur = item.get("duration_seconds")
                    dur_txt = f" ({dur:.1f}s)" if isinstance(dur, (int, float)) else ""
                    if len(playback_items) > 1:
                        st.caption(f"Submission {idx}: {label}{dur_txt}")
                    st.video(str(item["source"]))
        _render_assessment(conv, s.get("state_data"))
    with tab_conv:
        if conv:
            render_conversation(conv, include_internal=True)
        else:
            st.info("No conversation recorded.")
    with tab_reports:
        if not reports:
            st.caption("The educator has not reported any issues for this session.")
        for f in reports:
            _render_report(f)


@st.dialog("Case review", width="large")
def _review_dialog(item, admin: dict):
    cfg = QUEUE_KINDS[item["kind"]]
    st.markdown(_badge(*cfg["badge"]))
    st.markdown(f"### {_educator(item['record'])}")
    st.caption(cfg["help"])

    if item["kind"] in ("hold", "conduct"):
        st.error(item["summary"])
    elif item["kind"] == "report":
        _render_report(item["flag"])

    if item.get("session"):
        _render_session_detail(
            item["session"], admin=admin, view_source="case_review_dialog"
        )
    else:
        st.info("The session linked to this report could not be found.")

    st.divider()
    _render_resolution(item, admin)


# ── Tabs ─────────────────────────────────────────────────────

def _render_queue(queue, admin: dict):
    if not any(queue.values()):
        st.success("All clear. No sessions are waiting for action.")
        return

    for kind, items in queue.items():
        if not items:
            continue
        cfg = QUEUE_KINDS[kind]
        st.markdown(f"#### {cfg['title']} ({len(items)})")
        st.caption(cfg["help"])
        for item in items:
            session_id = (item.get("session") or {}).get("id") or item["record"].get("session_id")
            with st.container(border=True):
                info, action = st.columns([5, 1], vertical_alignment="center")
                with info:
                    st.markdown(f"{_badge(*cfg['badge'])} **{_educator(item['record'])}**")
                    st.caption(
                        f"Session {_short_id(session_id)}  ·  {item['when']}  ·  {item['summary']}"
                    )
                if action.button("Review", key=f"open_{item['key']}", type="primary", width="stretch"):
                    _review_dialog(item, admin)


def _render_sessions(sessions, admin: dict):
    f_status, f_query = st.columns([2, 3])
    status_options = list(dict.fromkeys([*STATUS_LABELS.values(), IN_PROGRESS]))
    picked = f_status.multiselect(
        "Status", status_options, placeholder="All statuses", key="admin_status_filter"
    )
    query = (
        f_query.text_input(
            "Search", placeholder="Educator ID, name or session ID", key="admin_name_filter"
        )
        .strip()
        .lower()
    )

    view = [
        s
        for s in sessions
        if (not picked or _status(s["phase"]) in picked)
        and (
            not query
            or query in f"{s.get('educator_id')} {s.get('educator_name')} {s['id']}".lower()
        )
    ]
    if not view:
        st.info("No sessions match these filters.")
        return

    rows = []
    for s in view:
        scores = _latest_scores(s["conversation"])
        rows.append(
            {
                "Started": s.get("created_at"),
                "Educator": s.get("educator_id") or "Unknown",
                "Name": s.get("educator_name") or "",
                "Status": _status(s["phase"]),
                "Pedagogy": _score(scores.get("pedagogy_score")),
                "Technical": _score(scores.get("tech_accuracy_score")),
                "Communication": _score(scores.get("communication_score")),
                "Videos": sum(
                    1
                    for e in s["conversation"]
                    if isinstance(e, dict) and e.get("type") == "answer"
                ),
                "Session": _short_id(s["id"]),
            }
        )

    score_col = st.column_config.NumberColumn(format="%d/10")
    event = st.dataframe(
        rows,
        hide_index=True,
        width="stretch",
        on_select="rerun",
        selection_mode="single-row",
        key=f"admin_sessions_{abs(hash((tuple(picked), query)))}",
        column_config={
            "Started": st.column_config.DatetimeColumn(format="DD MMM YYYY, HH:mm"),
            "Pedagogy": score_col,
            "Technical": score_col,
            "Communication": score_col,
        },
    )

    selected = event.selection.rows
    if not selected or selected[0] >= len(view):
        st.caption("Select a row to view the full session.")
        return

    s = view[selected[0]]
    with st.container(border=True):
        head, action = st.columns([4, 1], vertical_alignment="center")
        head.markdown(f"#### {_educator(s)}")
        if s["phase"] in ADMIN_PENDING_PHASES and can_review_sessions(admin):
            if action.button(
                "Open case review",
                key=f"open_table_{s['id']}",
                type="primary",
                width="stretch",
            ):
                _review_dialog(_session_item(s), admin)
        _render_session_detail(s, admin=admin, view_source="sessions_table")


_POOL_GROUPS = (
    ("Master presenters", "Communication 8 or above, no pillar below 5."),
    ("Subject experts", "Technical accuracy 8 or above, no pillar below 5."),
    ("Engaging teachers", "Pedagogy 8 or above, no pillar below 5."),
    ("Needs coaching", "At least one pillar below 5."),
)


def _render_talent_pool(sessions):
    st.caption("Based on each educator's most recent completed evaluation.")

    latest = {}
    for s in sessions:  # newest first
        ed = s.get("educator_id")
        if not ed or ed in latest or s["phase"] not in ("CERTIFIED", "ESCALATED", "NOT_CERTIFIED"):
            continue
        scores = _latest_scores(s["conversation"])
        if scores:
            latest[ed] = (s, scores)

    groups = {title: [] for title, _ in _POOL_GROUPS}
    rows = []
    for s, scores in latest.values():
        p = _score(scores.get("pedagogy_score")) or 0
        t = _score(scores.get("tech_accuracy_score")) or 0
        c = _score(scores.get("communication_score")) or 0
        if min(p, t, c) < 5:
            groups["Needs coaching"].append(s)
        else:
            if c >= 8:
                groups["Master presenters"].append(s)
            if t >= 8:
                groups["Subject experts"].append(s)
            if p >= 8:
                groups["Engaging teachers"].append(s)
        rows.append(
            {
                "Educator": s.get("educator_id"),
                "Name": s.get("educator_name") or "",
                "Pedagogy": p,
                "Technical": t,
                "Communication": c,
                "Latest outcome": _status(s["phase"]),
                "Assessed": s.get("created_at"),
            }
        )

    cols = st.columns(len(_POOL_GROUPS))
    for col, (title, desc) in zip(cols, _POOL_GROUPS):
        with col.container(border=True):
            members = groups[title]
            st.metric(title, len(members))
            st.caption(desc)
            if members:
                st.markdown("\n".join(f"- {_educator(m)}" for m in members))

    if rows:
        score_col = st.column_config.NumberColumn(format="%d/10")
        st.dataframe(
            rows,
            hide_index=True,
            width="stretch",
            column_config={
                "Assessed": st.column_config.DatetimeColumn(format="DD MMM YYYY, HH:mm"),
                "Pedagogy": score_col,
                "Technical": score_col,
                "Communication": score_col,
            },
        )
    else:
        st.info("No completed evaluations yet.")


def _format_audit_actor(entry: dict) -> str:
    name = (entry.get("admin_name") or "").strip()
    email = (entry.get("admin_email") or "").strip()
    aid = str(entry.get("admin_id") or "").strip()
    if name and email:
        return f"{name} ({email})"
    return email or name or (aid[:8] if aid else "System")


def _format_audit_target(entry: dict) -> str:
    ttype = (entry.get("target_type") or "").strip()
    tid = (entry.get("target_id") or "").strip()
    if ttype and tid:
        return f"{ttype}:{_short_id(tid)}"
    return tid or ttype or "-"


def _render_audit_log(admin: dict):
    """Read-only Audit Log tab restricted to SENIOR_REVIEWER and SUPERADMIN."""
    if not can_view_audit_logs(admin):
        st.error("Access denied: Audit logs are restricted to Senior Reviewers and Superadmins.")
        return

    st.caption(
        "Append-only record of administrator sign-ins, session reviews, dispute resolutions, and case views."
    )

    distinct_actions = list_distinct_audit_actions()
    action_options = ["All actions", *distinct_actions]

    c_action, c_actor, c_limit = st.columns([2, 3, 1])
    picked_action = c_action.selectbox(
        "Action",
        action_options,
        index=0,
        key="admin_audit_action_filter",
    )
    actor_query = c_actor.text_input(
        "Filter by admin",
        placeholder="Admin name, email or ID",
        key="admin_audit_actor_filter",
    ).strip()
    limit_val = c_limit.selectbox(
        "Rows",
        [50, 100, 250],
        index=1,
        key="admin_audit_limit_filter",
    )

    action_filter = None if picked_action == "All actions" else picked_action
    entries = list_audit_logs(
        limit=int(limit_val),
        action_filter=action_filter,
        admin_filter=actor_query or None,
    )

    if not entries:
        st.info("No audit log entries match these filters.")
        return

    table_rows = [
        {
            "Timestamp": e.get("created_at"),
            "Admin": _format_audit_actor(e),
            "Action": e.get("action") or "-",
            "Target": _format_audit_target(e),
            "Reason": e.get("reason") or "-",
        }
        for e in entries
    ]
    st.dataframe(
        table_rows,
        hide_index=True,
        width="stretch",
        column_config={
            "Timestamp": st.column_config.DatetimeColumn(format="DD MMM YYYY, HH:mm:ss"),
        },
    )

    st.markdown("##### Detailed State Changes")
    for e in entries[:50]:
        ts = _fmt_dt(e.get("created_at"))
        actor = _format_audit_actor(e)
        target = _format_audit_target(e)
        label = f"{ts}  ·  {e.get('action')}  ·  {actor}  ·  {target}"
        with st.expander(label):
            st.caption(
                f"Audit ID #{e.get('id')}  ·  Target: `{e.get('target_type') or '-'}` / `{e.get('target_id') or '-'}`"
                + (f"  ·  Reason: {e.get('reason')}" if e.get("reason") else "")
            )
            col_before, col_after = st.columns(2)
            with col_before:
                st.markdown("**Before state**")
                if e.get("before_state") is not None:
                    st.code(
                        json.dumps(e["before_state"], indent=2, default=str),
                        language="json",
                    )
                else:
                    st.caption("None")
            with col_after:
                st.markdown("**After state**")
                if e.get("after_state") is not None:
                    st.code(
                        json.dumps(e["after_state"], indent=2, default=str),
                        language="json",
                    )
                else:
                    st.caption("None")


# ── Entry point ──────────────────────────────────────────────

def _render_login():
    _, mid, _ = st.columns([1, 1.25, 1])
    with mid:
        if not has_any_active_admin():
            st.info(
                "No active administrator accounts exist yet. Create your first `SUPERADMIN` via CLI:\n\n"
                "`python scripts/manage_admins.py create --email you@example.com --name \"Your Name\" --role SUPERADMIN`"
            )

        with st.form("admin_login"):
            st.markdown("#### Administrator Sign In")
            st.caption("Sign in with your named administrator email and password.")
            st.text_input("Email", key="admin_email_input", placeholder="name@oll.co")
            st.text_input("Password", type="password", key="admin_pw_input")
            st.form_submit_button(
                "Sign in",
                on_click=_handle_admin_login,
                type="primary",
                width="stretch",
            )

        login_err = st.session_state.get("admin_login_error")
        if login_err:
            st.error(login_err)


def render_admin_dashboard():
    admin = _get_authenticated_admin()
    if not admin:
        _render_login()
        return

    # Sidebar identity & logout
    st.sidebar.markdown("### OLL Admin Console")
    st.sidebar.markdown(f"**{admin['name']}**  \n{_role_badge(admin['role'])}")
    st.sidebar.caption(admin["email"])
    st.sidebar.button(
        "Logout",
        key="admin_sidebar_logout_btn",
        on_click=_handle_admin_logout,
        width="stretch",
    )

    notice = st.session_state.pop("admin_notice", None)
    if notice:
        st.toast(notice)

    sessions, flags = _load_admin_data()
    queue = _build_queue(sessions, flags)
    pending = sum(len(items) for items in queue.values())

    head, identity_col, logout_col = st.columns([4, 2, 1], vertical_alignment="center")
    with head:
        st.markdown("## Admin Dashboard")
        st.caption("Review flagged sessions, record decisions and track educator performance.")
    with identity_col:
        st.markdown(f"**{admin['name']}** {_role_badge(admin['role'])}")
        st.caption(admin["email"])
    logout_col.button(
        "Logout",
        key="admin_header_logout_btn",
        on_click=_handle_admin_logout,
        width="stretch",
    )

    week_ago = datetime.now() - timedelta(days=LIMIT_WINDOW_DAYS)
    statuses = [_status(s["phase"]) for s in sessions]
    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Total sessions", len(sessions), border=True)
    m2.metric(
        f"Last {LIMIT_WINDOW_DAYS} days",
        sum(
            1
            for s in sessions
            if isinstance(s.get("created_at"), datetime)
            and s["created_at"].replace(tzinfo=None) >= week_ago
        ),
        border=True,
    )
    m3.metric("Certified", statuses.count("Certified"), border=True)
    m4.metric("Not certified", statuses.count("Not certified"), border=True)
    m5.metric("Awaiting action", pending, border=True)

    show_audit_tab = can_view_audit_logs(admin)
    tab_titles = ["Action queue", "Sessions", "Talent pool"]
    if show_audit_tab:
        tab_titles.append("Audit log")

    rendered_tabs = st.tabs(tab_titles)
    with rendered_tabs[0]:
        _render_queue(queue, admin)
    with rendered_tabs[1]:
        _render_sessions(sessions, admin)
    with rendered_tabs[2]:
        _render_talent_pool(sessions)
    if show_audit_tab:
        with rendered_tabs[3]:
            _render_audit_log(admin)
