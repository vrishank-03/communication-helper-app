"""
Render the evaluation conversation as structured UI cards.

- Educator Portal passes `include_internal=False` so internal moderation
  evidence and scores remain withheld from educators.
- Admin Dashboard (and direct `render_conversation(conv)` calls) render
  `conduct_flag` evidence cards so reviewers can inspect severity, categories,
  rationale, and verbatim excerpts.
"""

import re

import streamlit as st

# Older records have internal notes appended to the summary; never show them to educators.
_SYSTEM_NOTE_RE = re.compile(r"\s*\(System Note:.*?\)\s*$", re.S)


def _normalize_evidence(raw_evidence) -> list[str]:
    if not raw_evidence:
        return []
    if isinstance(raw_evidence, str):
        cleaned = raw_evidence.strip()
        return [cleaned] if cleaned else []
    if isinstance(raw_evidence, (list, tuple)):
        return [str(item).strip() for item in raw_evidence if str(item).strip()]
    return []


def render_conversation(conversation=None, *, include_internal: bool = True):
    """Render the conversation as structured coaching and review cards."""
    entries = (
        conversation
        if conversation is not None
        else st.session_state.get("conversation", [])
    )

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        t = entry.get("type")

        if t == "scenario":
            st.markdown("### Practical Scenario")
            st.info(entry.get("content"))

        elif t == "video_eval":
            s = entry.get("scores", {})
            st.markdown("### Initial Delivery Feedback")
            with st.container():
                st.markdown(
                    f"**Communication Approach:** "
                    f"{s.get('tone_verdict', 'Professional')}"
                )
                col_s, col_w = st.columns(2)
                with col_s:
                    st.success(
                        f"**Core Strengths:**\n"
                        f"{s.get('strengths', 'Clear communication observed.')}"
                    )
                with col_w:
                    st.warning(
                        f"**Areas for Growth:**\n"
                        f"{s.get('weaknesses', 'Review prompt criteria.')}"
                    )
                if s.get("actionable_fixes"):
                    st.markdown("**Recommended Adjustments:**")
                    for i, fix in enumerate(s["actionable_fixes"], 1):
                        st.markdown(f"{i}. {fix}")
                if s.get("phrase_original") and s.get("phrase_upgrade"):
                    st.markdown("**Language Enhancement:**")
                    st.markdown(
                        f"Instead of: _{s['phrase_original']}_\n\n"
                        f"Try: **{s['phrase_upgrade']}**"
                    )
            if s.get("transcript"):
                with st.expander("View Transcript"):
                    st.text(s["transcript"])
            st.markdown("---")

        elif t == "question":
            st.markdown(
                f"<div class='q-card'>"
                f"<strong>Follow-up Demonstration:</strong> <br>"
                f"{entry.get('content')}</div>",
                unsafe_allow_html=True,
            )

        elif t == "answer":
            st.markdown(
                "<div class='a-card'>"
                "<em>Response submitted for evaluation.</em>"
                "</div>",
                unsafe_allow_html=True,
            )

        elif t == "answer_eval":
            is_pass = entry.get("quality") == "SATISFACTORY"
            css = "eval-pass" if is_pass else "eval-fail"
            label = "Effective Approach" if is_pass else "Needs Refinement"

            st.markdown(
                f"<div class='{css}'>"
                f"<strong>[{label}]</strong> "
                f"{entry.get('assessment', '')}<br><br>"
                f"<strong>Key Takeaway:</strong> "
                f"<em>{entry.get('key_insight', '')}</em>"
                f"</div>",
                unsafe_allow_html=True,
            )
            if not is_pass and entry.get("model_answer"):
                st.markdown(
                    f"<div class='model-ans'>"
                    f"<strong>Recommended Classroom Response:</strong><br>"
                    f"{entry['model_answer']}"
                    f"</div>",
                    unsafe_allow_html=True,
                )
            if entry.get("transcript"):
                with st.expander("View Transcript"):
                    st.text(entry["transcript"])

        elif t == "conduct_flag":
            if not include_internal:
                continue
            severity = str(entry.get("severity") or "FLAGGED").upper()
            categories = [str(c) for c in (entry.get("categories") or []) if c]
            rationale = (entry.get("rationale") or "").strip()
            evidence_items = _normalize_evidence(entry.get("evidence"))

            cat_text = f" ({', '.join(categories)})" if categories else ""
            header = f"**Conduct Flag — Severity: {severity}{cat_text}**"
            body = f"{header}\n\n{rationale}" if rationale else header

            with st.container(border=True):
                st.error(body)
                if evidence_items:
                    st.caption("Verbatim evidence excerpts:")
                    for excerpt in evidence_items:
                        st.code(excerpt, language=None)

        elif t == "round_decision":
            dec = entry.get("decision")
            summary = _SYSTEM_NOTE_RE.sub("", entry.get("summary") or "").strip()
            if dec == "CERTIFIED":
                st.success(f"**Evaluation Status: Certified.** {summary}")
            else:
                st.info(f"**Evaluation Status: Under Review.** {summary}")
            st.markdown("---")

        elif t == "admin_review":
            title, box = _REVIEW_MESSAGES.get(
                entry.get("action"), ("Reviewer update.", st.info)
            )
            note = (entry.get("note") or "").strip()
            box(f"**{title}**" + (f"\n\nReviewer note: {note}" if note else ""))


_REVIEW_MESSAGES = {
    "CERTIFIED": (
        "Reviewer decision: Certified. A Master Trainer has reviewed your session and confirmed certification.",
        st.success,
    ),
    "NOT_CERTIFIED": (
        "Reviewer decision: Not certified. A Master Trainer has reviewed your session.",
        st.warning,
    ),
    "HOLD_CLEARED": (
        "Review complete. The hold on your session has been lifted. Please record and submit an original response to continue.",
        st.info,
    ),
    "VIOLATION_CONFIRMED": (
        "This session was closed following a submission integrity review.",
        st.error,
    ),
    "CONDUCT_CLEARED": (
        "Review complete. The conduct hold on your session has been lifted. Please record and submit an original response to continue.",
        st.info,
    ),
    "CONDUCT_CONFIRMED": (
        "This session was closed following a professional conduct review.",
        st.error,
    ),
    "REOPENED": (
        "Your session has been reopened. Please submit your response again.",
        st.info,
    ),
}
