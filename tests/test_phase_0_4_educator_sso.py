# tests/test_phase_0_4_educator_sso.py
"""
Phase 0.4 tests: LMS SSO handoff (stdlib HS256 JWT), JIT educator sync, replay /
suspension enforcement, roster-only LOCAL_DEV sign-in, educator session lifecycle,
Streamlit AppTest wiring (query-param clearing, eviction, logout), and the
`scripts/manage_educators.py` CLI (add / import / suspend / unsuspend / mint-sso-link).
"""

import base64
import csv
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse
import uuid

from streamlit.testing.v1 import AppTest

from core import config as cfg
from core.database import get_conn
from services import educator_auth as ea

REPO_ROOT = Path(__file__).resolve().parent.parent
APP_PATH = str(REPO_ROOT / "app.py")
SECRET = f"phase04-test-secret-{uuid.uuid4().hex}"


def _load_cli():
    spec = importlib.util.spec_from_file_location(
        "manage_educators_cli", REPO_ROOT / "scripts" / "manage_educators.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CLI = _load_cli()


def _b64(obj) -> str:
    raw = obj if isinstance(obj, bytes) else json.dumps(obj, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class _Phase04Base(unittest.TestCase):
    mode = "LMS_SSO"

    def setUp(self):
        self.tag = f"p04{uuid.uuid4().hex[:8]}"
        self.domain = f"{self.tag}.test.local"
        self._patches = [
            patch.object(cfg, "LMS_SSO_SECRET", SECRET),
            patch.object(cfg, "EDUCATOR_AUTH_MODE", self.mode),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        like_id = f"{self.tag.upper()}%"
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM educators WHERE upper(id) LIKE %s "
                    "OR external_lms_id LIKE %s OR email LIKE %s",
                    (like_id, f"{self.tag}%", f"%@{self.domain}"),
                )
                ids = [r[0] for r in cur.fetchall()]
                cur.execute(
                    "DELETE FROM auth_sessions WHERE subject_type = 'EDUCATOR' AND subject_id = ANY(%s)",
                    (ids,),
                )
                cur.execute(
                    "DELETE FROM sso_consumed_tokens WHERE subject_id LIKE %s", (f"{self.tag}%",)
                )
                cur.execute("SET LOCAL app.audit_test_cleanup = 'allow'")
                cur.execute(
                    "DELETE FROM admin_audit_log WHERE target_type = 'educator' AND target_id = ANY(%s)",
                    (ids,),
                )
                cur.execute("DELETE FROM educators WHERE id = ANY(%s)", (ids,))
                cur.execute("DELETE FROM cohorts WHERE name LIKE %s", (f"{self.tag}%",))
            conn.commit()

    # helpers
    def sub(self, n=1) -> str:
        return f"{self.tag}-lms-{n}"

    def eid(self, n=1) -> str:
        return f"{self.tag.upper()}-ED-{n}"

    def email(self, local="teacher") -> str:
        return f"{local}@{self.domain}"

    def token(self, n=1, *, name="Asha Rao", secret=SECRET, **kw) -> str:
        claims = ea.build_lms_sso_claims(sub=self.sub(n), name=name, **kw)
        return ea.sign_lms_sso_token(claims, secret=secret)

    def db_scalar(self, sql, params=()):
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(sql, params)
                row = cur.fetchone()
        return row[0] if row else None


# ── 1. JWT verification ──────────────────────────────────────

class TestPhase04Jwt(_Phase04Base):
    def test_valid_token_roundtrip_and_educator_id_defaults_to_sub(self):
        claims = ea.verify_lms_sso_token(self.token(email=self.email().upper()))
        self.assertEqual(claims["sub"], self.sub())
        self.assertEqual(claims["role"], "TEACHER")
        self.assertEqual(claims["educator_id"], self.sub().upper())
        self.assertEqual(claims["email"], self.email())

    def test_tampered_signature_and_wrong_secret_rejected(self):
        tok = self.token()
        h, p, s = tok.split(".")
        forged_payload = json.loads(base64.urlsafe_b64decode(p + "=" * (-len(p) % 4)))
        forged_payload["sub"] = "attacker"
        with self.assertRaises(ea.InvalidSSOTokenError):
            ea.verify_lms_sso_token(f"{h}.{_b64(forged_payload)}.{s}")
        flipped = s[:-2] + ("AA" if s[-2:] != "AA" else "BB")
        with self.assertRaises(ea.InvalidSSOTokenError):
            ea.verify_lms_sso_token(f"{h}.{p}.{flipped}")
        with self.assertRaises(ea.InvalidSSOTokenError):
            ea.verify_lms_sso_token(self.token(secret="some-other-secret"))

    def test_alg_none_wrong_alg_missing_alg_and_malformed_rejected(self):
        now = int(time.time())
        payload = _b64(ea.build_lms_sso_claims(sub=self.sub(), name="X", now=now))
        for header in ({"alg": "none", "typ": "JWT"}, {"alg": "RS256"}, {"typ": "JWT"}, {"alg": "hs256"}):
            h = _b64(header)
            import hashlib, hmac  # noqa: E401
            sig = _b64(hmac.new(SECRET.encode(), f"{h}.{payload}".encode(), hashlib.sha256).digest())
            for tok in (f"{h}.{payload}.{sig}", f"{h}.{payload}.", f"{h}.{payload}"):
                with self.assertRaises(ea.InvalidSSOTokenError, msg=f"{header} {tok[-5:]}"):
                    ea.verify_lms_sso_token(tok)
        for bad in ("", "abc", "a.b", "a..c", "!!.@@.##", "a.b.c.d"):
            with self.assertRaises(ea.InvalidSSOTokenError):
                ea.verify_lms_sso_token(bad)

    def test_expiry_skew_future_iat_and_excessive_ttl(self):
        now = int(time.time())
        with self.assertRaises(ea.SSOTokenExpiredError):
            ea.verify_lms_sso_token(self.token(now=now - 400, ttl_seconds=300))
        # Expired 10s ago but inside 30s clock-skew allowance -> accepted
        ea.verify_lms_sso_token(self.token(now=now - 310, ttl_seconds=300))
        with self.assertRaises(ea.SSOTokenExpiredError):
            ea.verify_lms_sso_token(self.token(now=now + 120, ttl_seconds=60))
        with self.assertRaises(ea.InvalidSSOTokenError):
            ea.verify_lms_sso_token(self.token(ttl_seconds=3600))

    def test_wrong_role_and_missing_claims_rejected(self):
        with self.assertRaises(ea.InvalidSSOTokenError):
            ea.verify_lms_sso_token(self.token(role="ADMIN"))
        base = ea.build_lms_sso_claims(sub=self.sub(), name="Asha")
        for missing in ("sub", "name", "jti", "iat", "exp", "role"):
            claims = {k: v for k, v in base.items() if k != missing}
            with self.assertRaises(ea.InvalidSSOTokenError, msg=missing):
                ea.verify_lms_sso_token(ea.sign_lms_sso_token(claims))
        bad_iat = {**base, "iat": str(base["iat"])}
        with self.assertRaises(ea.InvalidSSOTokenError):
            ea.verify_lms_sso_token(ea.sign_lms_sso_token(bad_iat))

    def test_missing_secret_fails_closed(self):
        tok = self.token()
        with patch.object(cfg, "LMS_SSO_SECRET", None):
            with self.assertRaises(ea.SSOConfigurationError):
                ea.verify_lms_sso_token(tok)
            with self.assertRaises(ea.SSOConfigurationError):
                ea.sign_lms_sso_token({"sub": "x"})
            with self.assertRaises(ea.SSOConfigurationError):
                ea.exchange_lms_sso_token(tok)


# ── 2. SSO exchange, JIT sync, replay, suspension ───────────

class TestPhase04Exchange(_Phase04Base):
    def test_jit_create_then_profile_update_and_hashed_session(self):
        res = ea.exchange_lms_sso_token(self.token(name="Asha Rao", email=self.email()), ip="10.0.0.1")
        ed = res["educator"]
        self.assertEqual(ed["id"], self.sub().upper())
        self.assertEqual(ed["external_lms_id"], self.sub())
        self.assertEqual(ed["status"], "ACTIVE")
        self.assertEqual(ed["email"], self.email())
        self.assertIsNotNone(ea.validate_educator_session(res["token"]))
        self.assertEqual(
            self.db_scalar("SELECT COUNT(*) FROM auth_sessions WHERE token_hash = %s", (res["token"],)), 0
        )
        self.assertEqual(
            self.db_scalar("SELECT COUNT(*) FROM sso_consumed_tokens WHERE subject_id = %s", (self.sub(),)), 1
        )

        res2 = ea.exchange_lms_sso_token(
            self.token(name="Asha R. Menon", email=self.email("asha.new"), educator_id="ignored-id")
        )
        self.assertEqual(res2["educator"]["id"], ed["id"])
        self.assertEqual(res2["educator"]["name"], "Asha R. Menon")
        self.assertEqual(res2["educator"]["email"], self.email("asha.new"))
        self.assertEqual(self.db_scalar("SELECT COUNT(*) FROM educators WHERE external_lms_id = %s", (self.sub(),)), 1)

    def test_replayed_jti_rejected(self):
        tok = self.token()
        ea.exchange_lms_sso_token(tok)
        with self.assertRaises(ea.SSOTokenReplayError):
            ea.exchange_lms_sso_token(tok)

    def test_links_invited_roster_row_by_educator_id_and_by_email(self):
        ea.upsert_educator(self.eid(1), "Roster One")
        res = ea.exchange_lms_sso_token(self.token(1, name="LMS One", educator_id=self.eid(1)))
        self.assertEqual(res["educator"]["id"], self.eid(1))
        self.assertEqual(res["educator"]["status"], "ACTIVE")
        self.assertEqual(res["educator"]["external_lms_id"], self.sub(1))

        ea.upsert_educator(self.eid(2), "Roster Two", email=self.email("two"))
        res2 = ea.exchange_lms_sso_token(self.token(2, name="LMS Two", email=self.email("TWO")))
        self.assertEqual(res2["educator"]["id"], self.eid(2))
        self.assertEqual(res2["educator"]["external_lms_id"], self.sub(2))

    def test_identity_conflict_rejected(self):
        ea.upsert_educator(self.eid(1), "Linked", external_lms_id=self.sub(9))
        with self.assertRaises(ea.EducatorIdentityConflictError):
            ea.exchange_lms_sso_token(self.token(1, educator_id=self.eid(1)))

    def test_suspended_and_archived_rejected_even_with_valid_token(self):
        ea.upsert_educator(self.eid(1), "Sus", external_lms_id=self.sub(1))
        ea.suspend_educator(self.eid(1), f"Conduct review {self.tag}")
        with self.assertRaises(ea.EducatorBlockedError) as ctx:
            ea.exchange_lms_sso_token(self.token(1))
        self.assertIn("Conduct review", str(ctx.exception))
        self.assertEqual(ea.get_educator(self.eid(1))["status"], "SUSPENDED")

        ea.upsert_educator(self.eid(2), "Arch", external_lms_id=self.sub(2))
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE educators SET status = 'ARCHIVED' WHERE id = %s", (self.eid(2),))
            conn.commit()
        with self.assertRaises(ea.EducatorBlockedError) as ctx2:
            ea.exchange_lms_sso_token(self.token(2))
        self.assertEqual(ctx2.exception.status, "ARCHIVED")
        self.assertEqual(
            self.db_scalar(
                "SELECT COUNT(*) FROM auth_sessions WHERE subject_type='EDUCATOR' AND subject_id = ANY(%s)",
                ([self.eid(1), self.eid(2)],),
            ),
            0,
        )

    def test_suspend_revokes_live_sessions_unsuspend_and_logout(self):
        res = ea.exchange_lms_sso_token(self.token(1))
        ed_id = res["educator"]["id"]
        out = ea.suspend_educator(ed_id, "Investigation")
        self.assertEqual(out["revoked_sessions"], 1)
        self.assertIsNone(ea.validate_educator_session(res["token"]))
        ea.unsuspend_educator(ed_id)
        self.assertIsNone(ea.validate_educator_session(res["token"]))  # stays revoked
        res2 = ea.exchange_lms_sso_token(self.token(1))
        self.assertIsNotNone(ea.validate_educator_session(res2["token"]))
        self.assertTrue(ea.logout_educator_session(res2["token"]))
        self.assertIsNone(ea.validate_educator_session(res2["token"]))
        self.assertFalse(ea.logout_educator_session(res2["token"]))


# ── 3. LOCAL_DEV roster sign-in ──────────────────────────────

class TestPhase04LocalDev(_Phase04Base):
    mode = "LOCAL_DEV"

    def test_roster_sign_in_unknown_rejected_and_blocked(self):
        ea.upsert_educator(self.eid(1), "Dev One", email=self.email("dev1"))
        res = ea.authenticate_local_dev_educator(self.eid(1).lower())
        self.assertEqual(res["educator"]["id"], self.eid(1))
        self.assertEqual(res["educator"]["status"], "ACTIVE")
        res2 = ea.authenticate_local_dev_educator(self.email("DEV1"))
        self.assertEqual(res2["educator"]["id"], self.eid(1))

        with self.assertRaises(ea.EducatorNotFoundError):
            ea.authenticate_local_dev_educator(self.eid(99))
        self.assertIsNone(ea.get_educator(self.eid(99)))

        ea.suspend_educator(self.eid(1), "Hold")
        with self.assertRaises(ea.EducatorBlockedError):
            ea.authenticate_local_dev_educator(self.eid(1))

    def test_local_dev_disabled_in_lms_sso_mode(self):
        ea.upsert_educator(self.eid(1), "Dev One")
        with patch.object(cfg, "EDUCATOR_AUTH_MODE", "LMS_SSO"):
            with self.assertRaises(ea.AuthModeError):
                ea.authenticate_local_dev_educator(self.eid(1))


# ── 4. Streamlit AppTest wiring ──────────────────────────────

def _texts(at) -> str:
    parts = [m.value for m in at.markdown] + [m.value for m in at.sidebar.markdown]
    parts += [e.value for e in at.error] + [e.value for e in at.info] + [e.value for e in at.success]
    parts += [c.value for c in at.caption] + [c.value for c in at.sidebar.caption]
    return " | ".join(str(p) for p in parts)


class TestPhase04AppSso(_Phase04Base):
    def _app(self):
        return AppTest.from_file(APP_PATH, default_timeout=20)

    def test_sso_handoff_clears_query_param_and_survives_refresh(self):
        at = self._app()
        at.query_params["sso_token"] = self.token(name="Asha Rao")
        at.run()
        self.assertFalse(at.exception)
        self.assertNotIn("sso_token", at.query_params)
        tok = at.session_state["educator_session_token"]
        self.assertIsNotNone(ea.validate_educator_session(tok))
        self.assertEqual(at.session_state["phase"], "NOT_STARTED")
        self.assertIn("Asha Rao", _texts(at))
        self.assertEqual(len(at.error), 0)

        at.run()  # refresh: no replay, still signed in
        self.assertFalse(at.exception)
        self.assertEqual(len(at.error), 0)
        self.assertEqual(at.session_state["educator_session_token"], tok)

    def test_invalid_replayed_and_suspended_tokens_show_errors_and_clear_param(self):
        tok = self.token(1)
        h, p, s = tok.split(".")
        cases = [(f"{h}.{p}.{s[:-3]}xyz", "signature")]
        ea.exchange_lms_sso_token(tok)
        cases.append((tok, "already been used"))
        ea.upsert_educator(self.eid(5), "Blocked", external_lms_id=self.sub(5))
        ea.suspend_educator(self.eid(5), "Policy hold")
        cases.append((self.token(5), "suspended"))

        for raw, expected in cases:
            at = self._app()
            at.query_params["sso_token"] = raw
            at.run()
            self.assertFalse(at.exception)
            self.assertNotIn("sso_token", at.query_params)
            self.assertEqual(at.session_state["phase"], "LOGIN")
            self.assertEqual(len(at.error), 1, msg=expected)
            self.assertIn(expected, at.error[0].value)

    def test_suspension_evicts_live_session_on_rerun(self):
        at = self._app()
        at.query_params["sso_token"] = self.token(1)
        at.run()
        ed_id = at.session_state["educator_id"]
        ea.suspend_educator(ed_id, "Live eviction test")
        at.run()
        self.assertFalse(at.exception)
        self.assertEqual(at.session_state["phase"], "LOGIN")
        self.assertIsNone(at.session_state["educator_session_token"])
        self.assertIn("expired or been revoked", at.error[0].value)

    def test_lms_mode_unauthenticated_screen_and_logout_revokes(self):
        at = self._app()
        at.run()
        self.assertFalse(at.exception)
        self.assertIn("OLL LMS Teacher Portal", _texts(at))
        self.assertEqual(len(at.text_input), 0)

        at.query_params["sso_token"] = self.token(1)
        at.run()
        tok = at.session_state["educator_session_token"]
        at.button(key="educator_logout_btn").click().run()
        self.assertFalse(at.exception)
        self.assertIsNone(ea.validate_educator_session(tok))
        self.assertEqual(at.session_state["phase"], "LOGIN")
        self.assertIn("signed out", _texts(at))

    def test_injected_identity_without_session_is_ignored(self):
        at = self._app()
        at.session_state["educator_id"] = self.eid(1)
        at.session_state["educator_name"] = "Spoof"
        at.session_state["phase"] = "NOT_STARTED"
        at.run()
        self.assertFalse(at.exception)
        self.assertEqual(at.session_state["phase"], "LOGIN")
        self.assertIsNone(at.session_state["educator_id"])

    def test_admin_view_smoke(self):
        at = self._app()
        at.query_params["view"] = "admin"
        at.run()
        self.assertFalse(at.exception)
        self.assertTrue(any("Administrator Sign In" in m.value for m in at.markdown))


class TestPhase04AppLocalDev(_Phase04Base):
    mode = "LOCAL_DEV"

    def test_roster_sign_in_and_unknown_rejection(self):
        ea.upsert_educator(self.eid(1), "Dev Teacher")
        at = AppTest.from_file(APP_PATH, default_timeout=20)
        at.run()
        self.assertFalse(at.exception)
        self.assertIn("sso_token", _texts(at))

        at.text_input(key="educator_login_identifier").set_value(self.eid(99))
        at.button(key="educator_login_btn").click().run()
        self.assertEqual(len(at.error), 1)
        self.assertIn("No registered educator", at.error[0].value)
        self.assertIsNone(ea.get_educator(self.eid(99)))

        at.text_input(key="educator_login_identifier").set_value(self.eid(1))
        at.button(key="educator_login_btn").click().run()
        self.assertFalse(at.exception)
        self.assertEqual(at.session_state["phase"], "NOT_STARTED")
        self.assertIn("Dev Teacher", _texts(at))
        self.assertIsNotNone(ea.validate_educator_session(at.session_state["educator_session_token"]))


# ── 5. CLI ───────────────────────────────────────────────────

class TestPhase04Cli(_Phase04Base):
    def cli(self, *argv) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = CLI.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_add_suspend_unsuspend(self):
        cohort = f"{self.tag}-cohort-a"
        args = ["add", "--id", self.eid(1), "--name", "Cli Teacher", "--email", self.email("cli"),
                "--lms-id", self.sub(1), "--phone", "+91-9000000000", "--cohort", cohort, "--first-time"]
        code, out, _ = self.cli(*args)
        self.assertEqual(code, 0)
        self.assertIn("CREATED", out)
        ed = ea.get_educator(self.eid(1))
        self.assertEqual(ed["status"], "INVITED")
        self.assertEqual(ed["cohort_name"], cohort)
        self.assertTrue(ed["first_time_educator"])
        self.assertIn("SKIPPED", self.cli(*args)[1])

        code, out, _ = self.cli("suspend", "--id", self.eid(1), "--reason", "CLI hold")
        self.assertEqual(code, 0)
        self.assertEqual(ea.get_educator(self.eid(1))["status"], "SUSPENDED")
        code, out, _ = self.cli("unsuspend", "--id", self.eid(1))
        self.assertEqual(code, 0)
        self.assertEqual(ea.get_educator(self.eid(1))["status"], "ACTIVE")
        self.assertEqual(self.cli("suspend", "--id", self.eid(77), "--reason", "x")[0], 1)
        self.assertIn(self.eid(1), self.cli("list")[1])

    def test_import_dry_run_then_idempotent_import(self):
        ea.upsert_educator(self.eid(3), "Old Name", external_lms_id=self.sub(3))
        ea.suspend_educator(self.eid(3), "Keep suspended")
        cohort = f"{self.tag}-cohort-b"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "roster.csv"
            with open(path, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["id", "name", "email", "lms_id", "phone", "cohort", "first_time"])
                w.writerow([self.eid(1), "Import One", self.email("i1"), self.sub(1), "", cohort, "yes"])
                w.writerow([self.eid(2), "Import Two", "", "", "", cohort, ""])
                w.writerow([self.eid(3), "New Name", "", "", "", "", ""])
                w.writerow([self.eid(4), "", "", "", "", "", ""])  # missing name -> error

            code, out, _ = self.cli("import", str(path), "--dry-run")
            self.assertIn("DRY RUN", out)
            self.assertIn("created=2 updated=1 skipped=0 errors=1", out)
            self.assertIsNone(ea.get_educator(self.eid(1)))
            self.assertEqual(self.db_scalar("SELECT COUNT(*) FROM cohorts WHERE name = %s", (cohort,)), 0)

            summary = ea.import_educators_from_csv(path)
            self.assertEqual((summary["created"], summary["updated"], summary["errors"]), (2, 1, 1))
            again = ea.import_educators_from_csv(path)
            self.assertEqual((again["created"], again["updated"], again["skipped"]), (0, 0, 3))

        self.assertEqual(ea.get_educator(self.eid(1))["status"], "INVITED")
        self.assertEqual(ea.get_educator(self.eid(1))["cohort_name"], cohort)
        ed3 = ea.get_educator(self.eid(3))
        self.assertEqual((ed3["name"], ed3["status"]), ("New Name", "SUSPENDED"))

    def test_mint_sso_link_produces_working_handoff(self):
        code, out, _ = self.cli(
            "mint-sso-link", "--lms-id", self.sub(1), "--name", "Minted Teacher",
            "--email", self.email("mint"), "--educator-id", self.eid(1),
            "--ttl", "120", "--base-url", "http://localhost:8501/",
        )
        self.assertEqual(code, 0)
        url = urlparse(out.strip())
        self.assertEqual(f"{url.scheme}://{url.netloc}{url.path}", "http://localhost:8501/")
        raw = parse_qs(url.query)["sso_token"][0]
        claims = ea.verify_lms_sso_token(raw)
        self.assertEqual(claims["exp"] - claims["iat"], 120)
        res = ea.exchange_lms_sso_token(raw)
        self.assertEqual(res["educator"]["id"], self.eid(1))

        code2, out2, _ = self.cli("mint-sso-link", "--lms-id", self.sub(2), "--name", "X", "--secret", "override-s3cret")
        self.assertEqual(code2, 0)
        raw2 = parse_qs(urlparse(out2.strip()).query)["sso_token"][0]
        self.assertEqual(ea.verify_lms_sso_token(raw2, secret="override-s3cret")["sub"], self.sub(2))

        with patch.object(cfg, "LMS_SSO_SECRET", None):
            code3, _, err3 = self.cli("mint-sso-link", "--lms-id", self.sub(3), "--name", "X")
        self.assertEqual(code3, 1)
        self.assertIn("LMS_SSO_SECRET", err3)


if __name__ == "__main__":
    unittest.main()
