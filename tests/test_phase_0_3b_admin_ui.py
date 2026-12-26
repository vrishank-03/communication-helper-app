# tests/test_phase_0_3b_admin_ui.py
"""
Phase 0.3B Unit & Streamlit AppTest Integration Tests:
- Email + Password admin login UI (`LOGIN_SUCCESS`, `LOGIN_FAILED`), header/sidebar
  name + role display, mid-session disable invalidation, and Logout (`LOGOUT` + token revocation)
- Role-gated **Audit log** tab visibility (`SENIOR_REVIEWER` & `SUPERADMIN` only;
  hidden from `REVIEWER` & `CONTENT_EDITOR`) + action filtering & before/after state display
- Per-session-state deduplicated `SESSION_VIEWED` audit logging across Streamlit reruns
- Mandatory authenticated reviewer attribution (`resolved_by`, `admin_review`) and
  transactional `admin_audit_log` writes (`before_state`, `after_state`, `reason`)
  on `resolve_session` and `resolve_report`
"""

import json
from pathlib import Path
import unittest
import uuid

from psycopg2.extras import RealDictCursor
from streamlit.testing.v1 import AppTest

from core.config import SECURITY_FLAG_REASON
from core.database import get_conn
from core.models import safe_json
from services import auth
from services.admin_auth import (
    create_admin,
    create_auth_session,
    set_admin_status,
    validate_auth_session,
)
from services.audit import list_audit_logs, record_admin_action
from services.review import ReviewError, resolve_report, resolve_session

APP_PATH = str(Path(__file__).resolve().parent.parent / "app.py")


class _Phase03BCleanupMixin:
    """Isolates all Phase 0.3B test records and cleans them up completely in tearDown."""

    def setUp(self):
        self._tag = f"p03b_{uuid.uuid4().hex[:8]}"
        self._domain = f"{self._tag}.test.local"
        self._educator_ids: list[str] = []
        self._session_ids: list[str] = []
        self._flag_ids: list[str] = []

    def tearDown(self):
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id::text FROM admins WHERE email LIKE %s",
                    (f"%@{self._domain}",),
                )
                admin_ids = [r[0] for r in cur.fetchall()]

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
                if self._flag_ids:
                    cur.execute(
                        "DELETE FROM evaluation_flags WHERE id = ANY(%s)",
                        (self._flag_ids,),
                    )
                if self._educator_ids:
                    cur.execute(
                        "DELETE FROM educators WHERE id = ANY(%s)",
                        (self._educator_ids,),
                    )

                if admin_ids:
                    cur.execute(
                        "DELETE FROM auth_sessions WHERE subject_id = ANY(%s)",
                        (admin_ids,),
                    )

                cur.execute("SET LOCAL app.audit_test_cleanup = 'allow'")
                targets = admin_ids + self._session_ids + self._flag_ids
                if admin_ids or targets:
                    cur.execute(
                        "DELETE FROM admin_audit_log "
                        "WHERE admin_id::text = ANY(%s) OR target_id = ANY(%s)",
                        (admin_ids, targets),
                    )
                cur.execute(
                    "DELETE FROM admin_audit_log "
                    "WHERE admin_email LIKE %s OR target_id LIKE %s OR reason LIKE %s",
                    (f"%{self._domain}%", f"%{self._tag}%", f"%{self._tag}%"),
                )

                if admin_ids:
                    cur.execute(
                        "DELETE FROM admins WHERE id::text = ANY(%s)",
                        (admin_ids,),
                    )
            conn.commit()

    def _make_admin(
        self,
        local_part: str,
        *,
        name: str,
        role: str,
        password: str = "AdminPass#2026",
    ) -> dict:
        return create_admin(
            name=name,
            email=f"{local_part}@{self._domain}",
            password=password,
            role=role,
            reason=f"seed {self._tag}",
        )

    def _make_educator_and_session(
        self,
        *,
        phase: str = "ESCALATED",
        conversation: list | None = None,
    ) -> tuple[str, str]:
        ed_id = f"ED_{self._tag.upper()}_{len(self._educator_ids) + 1}"
        self._educator_ids.append(ed_id)
        auth.ensure_educator(ed_id, f"Educator {len(self._educator_ids)}")

        sid = f"SES_{self._tag.upper()}_{len(self._session_ids) + 1}"
        self._session_ids.append(sid)
        conv = conversation or [
            {"type": "scenario", "content": "Explain Power Blox 5V output to Grade 3."},
            {
                "type": "round_decision",
                "round": 1,
                "decision": "ESCALATED",
                "summary": "Solid teaching delivery.",
                "system_note": "Educator did not meet the 8/10 mastery threshold across all pillars [P:8, T:7, C:8].",
                "scores": {
                    "pedagogy_score": 8,
                    "tech_accuracy_score": 7,
                    "communication_score": 8,
                },
            },
        ]
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO evaluation_sessions (
                        id, educator_id, scenario, nonce, phase, round_number,
                        conversation, state_data
                    )
                    VALUES (%s, %s, 'Test scenario', '123456', %s, 1, %s::jsonb, '{}'::jsonb)
                    """,
                    (sid, ed_id, phase, json.dumps(conv)),
                )
            conn.commit()
        return ed_id, sid


class TestPhase03BAdminLoginAndLogoutUI(_Phase03BCleanupMixin, unittest.TestCase):
    def test_login_failed_login_success_identity_display_and_logout_revocation(self):
        pw = "SuperTrainer#2026"
        admin = self._make_admin(
            "priya",
            name="Priya Sharma",
            role="SUPERADMIN",
            password=pw,
        )

        # 1. Unauthenticated /?view=admin shows Email + Password Sign In form
        at = AppTest.from_file(APP_PATH)
        at.query_params["view"] = "admin"
        at.run(timeout=15)
        self.assertFalse(at.exception)
        self.assertTrue(
            any("Administrator Sign In" in m.value for m in at.markdown),
            "Expected Administrator Sign In heading",
        )

        # 2. Failed login records LOGIN_FAILED and keeps dashboard locked
        at.text_input(key="admin_email_input").set_value(admin["email"])
        at.text_input(key="admin_pw_input").set_value("WrongPassword#999")
        at.button[0].click().run(timeout=15)
        self.assertFalse(at.exception)
        self.assertEqual(len(at.error), 1)
        self.assertIn("Invalid email or password", at.error[0].value)

        failed_logs = list_audit_logs(
            limit=10, action_filter="LOGIN_FAILED", admin_filter=admin["email"]
        )
        self.assertEqual(len(failed_logs), 1)
        self.assertEqual(failed_logs[0]["reason"], "invalid_password")

        # 3. Valid login records LOGIN_SUCCESS, creates auth_session, and shows Name + Role
        at.text_input(key="admin_email_input").set_value(admin["email"])
        at.text_input(key="admin_pw_input").set_value(pw)
        at.button[0].click().run(timeout=15)
        self.assertFalse(at.exception)

        raw_token = at.session_state["admin_session_token"]
        self.assertIsNotNone(validate_auth_session(raw_token, expected_subject_type="ADMIN"))

        all_md = " | ".join(m.value for m in at.markdown) + " | " + " | ".join(
            m.value for m in at.sidebar.markdown
        )
        self.assertIn("Admin Dashboard", all_md)
        self.assertIn("Priya Sharma", all_md)
        self.assertIn("SUPERADMIN", all_md)

        success_logs = list_audit_logs(
            limit=10, action_filter="LOGIN_SUCCESS", admin_filter=admin["email"]
        )
        self.assertEqual(len(success_logs), 1)

        # 4. Clicking Logout revokes the DB auth_session, writes LOGOUT audit row, and returns to login
        at.button(key="admin_header_logout_btn").click().run(timeout=15)
        self.assertFalse(at.exception)
        self.assertIsNone(validate_auth_session(raw_token, expected_subject_type="ADMIN"))
        self.assertTrue(
            any("Administrator Sign In" in m.value for m in at.markdown),
            "Expected login screen after logout",
        )

        logout_logs = list_audit_logs(
            limit=10, action_filter="LOGOUT", admin_filter=admin["email"]
        )
        self.assertEqual(len(logout_logs), 1)

    def test_disabled_admin_session_is_immediately_rejected_on_rerun(self):
        admin = self._make_admin("rahul", name="Rahul Verma", role="REVIEWER")
        sess = create_auth_session(subject_type="ADMIN", subject_id=admin["id"])

        at = AppTest.from_file(APP_PATH)
        at.query_params["view"] = "admin"
        at.session_state["admin_session_token"] = sess["token"]
        at.run(timeout=15)
        self.assertFalse(at.exception)
        self.assertTrue(any("Admin Dashboard" in m.value for m in at.markdown))

        # Disable account externally -> next rerun immediately evicts session to Sign In screen
        set_admin_status(admin["email"], "DISABLED", reason=f"revoke {self._tag}")
        at.run(timeout=15)
        self.assertFalse(at.exception)
        self.assertTrue(any("Administrator Sign In" in m.value for m in at.markdown))
        self.assertEqual(len(at.error), 1)
        self.assertIn("expired or been revoked", at.error[0].value)


class TestPhase03BRoleGatedAuditTab(_Phase03BCleanupMixin, unittest.TestCase):
    def _open_dashboard_as(self, admin: dict) -> AppTest:
        sess = create_auth_session(subject_type="ADMIN", subject_id=admin["id"])
        at = AppTest.from_file(APP_PATH)
        at.query_params["view"] = "admin"
        at.session_state["admin_session_token"] = sess["token"]
        at.run(timeout=15)
        self.assertFalse(at.exception)
        return at

    def test_audit_log_tab_visible_only_to_senior_reviewer_and_superadmin(self):
        reviewer = self._make_admin("rev", name="Reviewer User", role="REVIEWER")
        editor = self._make_admin("ed", name="Editor User", role="CONTENT_EDITOR")
        senior = self._make_admin("sr", name="Senior Reviewer", role="SENIOR_REVIEWER")
        superadmin = self._make_admin("sa", name="Super Admin", role="SUPERADMIN")

        # Record a known custom audit entry with before/after state to test filtering
        record_admin_action(
            action="SESSION_CERTIFIED",
            admin_id=senior["id"],
            admin_email=senior["email"],
            target_type="evaluation_session",
            target_id=f"SES_FILTER_{self._tag}",
            before_state={"phase": "ESCALATED"},
            after_state={"phase": "CERTIFIED"},
            reason=f"Certified in audit tab test ({self._tag})",
        )

        # REVIEWER & CONTENT_EDITOR: only 3 tabs, no Audit log controls rendered
        at_rev = self._open_dashboard_as(reviewer)
        self.assertEqual([t.label for t in at_rev.tabs], ["Action queue", "Sessions", "Talent pool"])

        at_ed = self._open_dashboard_as(editor)
        self.assertEqual([t.label for t in at_ed.tabs], ["Action queue", "Sessions", "Talent pool"])

        # SENIOR_REVIEWER: 4 tabs including Audit log
        at_sr = self._open_dashboard_as(senior)
        self.assertEqual(
            [t.label for t in at_sr.tabs],
            ["Action queue", "Sessions", "Talent pool", "Audit log"],
        )

        # SUPERADMIN: 4 tabs + action filter works cleanly
        at_sa = self._open_dashboard_as(superadmin)
        self.assertEqual(
            [t.label for t in at_sa.tabs],
            ["Action queue", "Sessions", "Talent pool", "Audit log"],
        )
        action_select = at_sa.selectbox(key="admin_audit_action_filter")
        self.assertIn("SESSION_CERTIFIED", action_select.options)
        action_select.select("SESSION_CERTIFIED").run(timeout=15)
        self.assertFalse(at_sa.exception)

        json_blocks = " | ".join(c.value for c in at_sa.code)
        self.assertIn('"phase": "ESCALATED"', json_blocks)
        self.assertIn('"phase": "CERTIFIED"', json_blocks)


class TestPhase03BSessionViewDeduplication(_Phase03BCleanupMixin, unittest.TestCase):
    def test_session_viewed_logged_once_per_session_across_reruns(self):
        admin = self._make_admin("viewer", name="Viewer Trainer", role="REVIEWER")
        _, sid_a = self._make_educator_and_session()
        _, sid_b = self._make_educator_and_session()

        def _view_harness():
            import streamlit as st
            from ui.admin import _render_session_detail

            target_sid = st.session_state.get("harness_sid")
            admin_ctx = st.session_state.get("harness_admin")
            s_obj = {
                "id": target_sid,
                "educator_id": "EMP-TEST",
                "phase": "ESCALATED",
                "conversation": [{"type": "scenario", "content": "Demo"}],
                "state_data": {},
                "flags": [],
            }
            _render_session_detail(s_obj, admin=admin_ctx, view_source="sessions_table")

        at = AppTest.from_function(_view_harness)
        at.session_state["admin_auth_session_id"] = f"auth_{self._tag}_1"
        at.session_state["harness_admin"] = admin
        at.session_state["harness_sid"] = sid_a

        # Run 3 consecutive Streamlit reruns viewing the same session sid_a
        at.run(timeout=10)
        at.run(timeout=10)
        at.run(timeout=10)
        self.assertFalse(at.exception)

        views_a = [
            r
            for r in list_audit_logs(
                limit=20, action_filter="SESSION_VIEWED", admin_filter=admin["email"]
            )
            if r["target_id"] == sid_a
        ]
        self.assertEqual(
            len(views_a),
            1,
            "Multiple Streamlit reruns of the same session must produce only 1 SESSION_VIEWED row",
        )

        # Switching to sid_b logs 1 row for sid_b without re-logging sid_a
        at.session_state["harness_sid"] = sid_b
        at.run(timeout=10)
        at.run(timeout=10)
        self.assertFalse(at.exception)

        all_views = list_audit_logs(
            limit=20, action_filter="SESSION_VIEWED", admin_filter=admin["email"]
        )
        self.assertEqual(sum(1 for r in all_views if r["target_id"] == sid_a), 1)
        self.assertEqual(sum(1 for r in all_views if r["target_id"] == sid_b), 1)


class TestPhase03BReviewAndDisputeAttribution(_Phase03BCleanupMixin, unittest.TestCase):
    def test_resolve_session_and_report_require_real_reviewer_and_write_audit_logs(self):
        senior = self._make_admin(
            "ananya", name="Ananya Krishnan", role="SENIOR_REVIEWER"
        )
        editor = self._make_admin(
            "content", name="Content Specialist", role="CONTENT_EDITOR"
        )

        ed_id, sid_escalated = self._make_educator_and_session(phase="ESCALATED")
        _, sid_hold = self._make_educator_and_session(phase="ESCALATED_PLAGIARISM")

        sec_flag_id = str(uuid.uuid4())
        dispute_flag_id = str(uuid.uuid4())
        self._flag_ids.extend([sec_flag_id, dispute_flag_id])

        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO evaluation_flags (id, session_id, educator_id, reason, details, status)
                    VALUES (%s, %s, %s, %s, 'Hash matched earlier session', 'OPEN'),
                           (%s, %s, %s, 'Feedback does not match what I said', 'Audio was clear', 'OPEN')
                    """,
                    (
                        sec_flag_id,
                        sid_hold,
                        ed_id,
                        SECURITY_FLAG_REASON,
                        dispute_flag_id,
                        sid_escalated,
                        ed_id,
                    ),
                )
            conn.commit()

        # 1. Anonymous, CONTENT_EDITOR, and generic "admin" callers are strictly rejected
        with self.assertRaises(ReviewError):
            resolve_session(sid_escalated, "CERTIFIED", "Approved", admin=None)
        with self.assertRaises(ReviewError):
            resolve_session(sid_escalated, "CERTIFIED", "Approved", admin=editor)
        with self.assertRaises(ReviewError):
            resolve_session(
                sid_escalated,
                "CERTIFIED",
                "Approved",
                admin={"id": "admin", "name": "admin", "email": "admin@local", "role": "REVIEWER", "status": "ACTIVE"},
            )
        with self.assertRaises(ReviewError):
            resolve_report(dispute_flag_id, "Checked", admin=None)

        # 2. Authenticated resolve_session records real admin in conversation & audit log
        expected_resolved_by = f"{senior['name']} ({senior['id']})"
        new_phase = resolve_session(
            sid_escalated,
            "CERTIFIED",
            "Verified strong classroom and technical demonstration.",
            admin=senior,
        )
        self.assertEqual(new_phase, "CERTIFIED")

        # Resolve security hold -> also populates evaluation_flags.resolved_by
        hold_phase = resolve_session(
            sid_hold,
            "VIOLATION_CONFIRMED",
            "Confirmed duplicate submission across accounts.",
            admin=senior,
        )
        self.assertEqual(hold_phase, "REJECTED")

        # 3. Authenticated resolve_report populates evaluation_flags.resolved_by & audit log
        resolve_report(
            dispute_flag_id,
            "Reviewed full transcript; scoring updated and certified.",
            admin=senior,
        )

        # Verify DB state on evaluation_sessions and evaluation_flags
        with get_conn() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT phase, conversation FROM evaluation_sessions WHERE id = %s",
                    (sid_escalated,),
                )
                srow = cur.fetchone()
                conv = safe_json(srow["conversation"], [])
                review_entry = conv[-1]
                self.assertEqual(review_entry["type"], "admin_review")
                self.assertEqual(review_entry["reviewer_id"], senior["id"])
                self.assertEqual(review_entry["reviewer_name"], "Ananya Krishnan")
                self.assertEqual(review_entry["reviewer_email"], senior["email"])
                self.assertEqual(review_entry["resolved_by"], expected_resolved_by)
                self.assertNotEqual(review_entry["resolved_by"].lower(), "admin")

                cur.execute(
                    "SELECT id, status, resolved_by, resolution_action FROM evaluation_flags WHERE id = ANY(%s)",
                    ([sec_flag_id, dispute_flag_id],),
                )
                flags_by_id = {r["id"]: dict(r) for r in cur.fetchall()}

        self.assertEqual(flags_by_id[sec_flag_id]["status"], "RESOLVED")
        self.assertEqual(flags_by_id[sec_flag_id]["resolved_by"], expected_resolved_by)
        self.assertEqual(flags_by_id[sec_flag_id]["resolution_action"], "VIOLATION_CONFIRMED")

        self.assertEqual(flags_by_id[dispute_flag_id]["status"], "RESOLVED")
        self.assertEqual(flags_by_id[dispute_flag_id]["resolved_by"], expected_resolved_by)
        self.assertEqual(flags_by_id[dispute_flag_id]["resolution_action"], "REPORT_RESOLVED")

        # Verify transactional admin_audit_log rows with before_state, after_state, and reason
        cert_logs = [
            r
            for r in list_audit_logs(
                limit=10, action_filter="SESSION_CERTIFIED", admin_filter=senior["id"]
            )
            if r["target_id"] == sid_escalated
        ]
        self.assertEqual(len(cert_logs), 1)
        self.assertEqual(cert_logs[0]["before_state"]["phase"], "ESCALATED")
        self.assertEqual(cert_logs[0]["after_state"]["phase"], "CERTIFIED")
        self.assertEqual(cert_logs[0]["after_state"]["resolved_by"], expected_resolved_by)
        self.assertIn("Verified strong classroom", cert_logs[0]["reason"])

        dispute_logs = [
            r
            for r in list_audit_logs(
                limit=10, action_filter="DISPUTE_RESOLVED", admin_filter=senior["id"]
            )
            if r["target_id"] == dispute_flag_id
        ]
        self.assertEqual(len(dispute_logs), 1)
        self.assertEqual(dispute_logs[0]["before_state"]["status"], "OPEN")
        self.assertEqual(dispute_logs[0]["after_state"]["status"], "RESOLVED")
        self.assertEqual(dispute_logs[0]["after_state"]["resolved_by"], expected_resolved_by)


if __name__ == "__main__":
    unittest.main()
