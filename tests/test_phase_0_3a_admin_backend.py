# tests/test_phase_0_3a_admin_backend.py
"""
Phase 0.3A Unit & Integration Tests:
- `hashlib.scrypt` password hashing, random 16-byte salts, explicit `maxmem` (n >= 2**15),
  and constant-time verification
- `authenticate_admin` login, wrong-password rejection, unknown-email rejection,
  and disabled-account rejection
- `auth_sessions` creation (SHA-256 hashed tokens only), validation, expiry,
  revocation, and automatic session revocation on admin disable / password reset
- Role-checking helpers (`has_role`, `require_role`, capability checks)
- Append-only `services/audit.py` (`record_admin_action`, secret scrubbing, `list_audit_logs`,
  no update/delete helpers, and PostgreSQL trigger blocking UPDATE/DELETE)
- `scripts/manage_admins.py` CLI (`create`, `list`, `disable`, `enable`, `reset-password`)
"""

from pathlib import Path
import subprocess
import sys
import unittest
import uuid

import psycopg2

from core.database import get_conn
from services import admin_auth, audit
from services.admin_auth import (
    AccountDisabledError,
    DuplicateAdminError,
    InvalidCredentialsError,
    PasswordPolicyError,
    PermissionDeniedError,
    authenticate_admin,
    can_approve_policy_exception,
    can_edit_content,
    can_review_sessions,
    create_admin,
    create_auth_session,
    hash_password,
    hash_session_token,
    has_role,
    is_superadmin,
    require_role,
    reset_admin_password,
    revoke_auth_session,
    set_admin_status,
    validate_auth_session,
    verify_password,
)
from services.audit import list_audit_logs, record_admin_action

REPO_ROOT = Path(__file__).resolve().parent.parent
CLI_SCRIPT = REPO_ROOT / "scripts" / "manage_admins.py"


class _AdminDBCleanupMixin:
    """Isolates test admins/sessions/audit rows by unique email domain and cleans up in tearDown."""

    def setUp(self):
        self._tag = f"p03a_{uuid.uuid4().hex[:10]}"
        self._domain = f"{self._tag}.test.local"

    def tearDown(self):
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id::text FROM admins WHERE email LIKE %s",
                    (f"%@{self._domain}",),
                )
                admin_ids = [r[0] for r in cur.fetchall()]

                if admin_ids:
                    cur.execute(
                        "DELETE FROM auth_sessions WHERE subject_id = ANY(%s)",
                        (admin_ids,),
                    )

                cur.execute(
                    "DELETE FROM auth_sessions WHERE subject_id LIKE %s",
                    (f"%{self._tag}%",),
                )

                # Use transaction-local test cleanup flag for temporary test audit rows only
                cur.execute("SET LOCAL app.audit_test_cleanup = 'allow'")
                if admin_ids:
                    cur.execute(
                        "DELETE FROM admin_audit_log WHERE admin_id::text = ANY(%s) OR target_id = ANY(%s)",
                        (admin_ids, admin_ids),
                    )
                cur.execute(
                    "DELETE FROM admin_audit_log WHERE admin_email LIKE %s OR target_id LIKE %s OR reason LIKE %s",
                    (f"%{self._domain}%", f"%{self._tag}%", f"%{self._tag}%"),
                )

                if admin_ids:
                    cur.execute(
                        "DELETE FROM admins WHERE id::text = ANY(%s)",
                        (admin_ids,),
                    )
            conn.commit()


class TestScryptPasswordHashing(unittest.TestCase):
    def test_scrypt_hash_format_random_16_byte_salt_and_verification(self):
        pw = "CorrectHorseBatteryStaple!2026"
        h1 = hash_password(pw)
        h2 = hash_password(pw)

        self.assertNotEqual(h1, h2, "Two hashes must use distinct random 16-byte salts")
        parts = h1.split("$")
        self.assertEqual(len(parts), 6)
        self.assertEqual(parts[0], "scrypt")
        self.assertEqual(int(parts[1]), 2**15)
        self.assertEqual(int(parts[2]), 8)
        self.assertEqual(int(parts[3]), 1)
        self.assertEqual(len(bytes.fromhex(parts[4])), 16)
        self.assertEqual(len(bytes.fromhex(parts[5])), 64)

        self.assertTrue(verify_password(pw, h1))
        self.assertTrue(verify_password(pw, h2))
        self.assertFalse(verify_password("WrongPassword!2026", h1))

    def test_scrypt_high_n_explicit_maxmem_and_policy_bounds(self):
        # Verify n = 2**16 (65536) succeeds cleanly with explicit maxmem (> 64 MiB required)
        high_n_hash = hash_password("HighWorkFactorPass!99", n=2**16, r=8, p=1)
        self.assertTrue(verify_password("HighWorkFactorPass!99", high_n_hash))
        self.assertFalse(verify_password("WrongPass!99", high_n_hash))

        # Password policy checks
        with self.assertRaises(PasswordPolicyError):
            hash_password("short")
        with self.assertRaises(PasswordPolicyError):
            hash_password("")

        # Malformed / corrupted stored hashes fail safely without raising
        self.assertFalse(verify_password("ValidLengthPass123", "not-a-valid-hash"))
        self.assertFalse(verify_password("ValidLengthPass123", "scrypt$notint$8$1$aa$bb"))
        self.assertFalse(verify_password("ValidLengthPass123", "scrypt$32768$8$1$abcd$abcd"))
        self.assertFalse(verify_password(None, high_n_hash))  # type: ignore[arg-type]


class TestRoleHelpers(unittest.TestCase):
    def test_role_capabilities_and_require_role(self):
        reviewer = {"id": "1", "role": "REVIEWER", "status": "ACTIVE"}
        senior = {"id": "2", "role": "SENIOR_REVIEWER", "status": "ACTIVE"}
        editor = {"id": "3", "role": "CONTENT_EDITOR", "status": "ACTIVE"}
        superadmin = {"id": "4", "role": "SUPERADMIN", "status": "ACTIVE"}
        disabled_super = {"id": "5", "role": "SUPERADMIN", "status": "DISABLED"}

        self.assertTrue(can_review_sessions(reviewer))
        self.assertTrue(can_review_sessions(senior))
        self.assertFalse(can_review_sessions(editor))
        self.assertTrue(can_review_sessions(superadmin))
        self.assertFalse(can_review_sessions(disabled_super))

        self.assertFalse(can_approve_policy_exception(reviewer))
        self.assertTrue(can_approve_policy_exception(senior))
        self.assertTrue(can_approve_policy_exception(superadmin))

        self.assertFalse(can_edit_content(reviewer))
        self.assertTrue(can_edit_content(editor))
        self.assertTrue(can_edit_content(superadmin))

        self.assertTrue(is_superadmin(superadmin))
        self.assertFalse(is_superadmin(senior))
        self.assertFalse(is_superadmin(disabled_super))
        self.assertFalse(has_role(None, "SUPERADMIN"))

        self.assertEqual(require_role(superadmin, "SUPERADMIN"), superadmin)
        with self.assertRaises(PermissionDeniedError):
            require_role(reviewer, "SUPERADMIN")
        with self.assertRaises(PermissionDeniedError):
            require_role(disabled_super, "SUPERADMIN")
        with self.assertRaises(PermissionDeniedError):
            require_role(None, "REVIEWER")


class TestAdminAuthAndSessions(_AdminDBCleanupMixin, unittest.TestCase):
    def test_create_authenticate_and_reject_wrong_unknown_or_disabled(self):
        email = f"Trainer.One@{self._domain}"
        pw = "MasterTrainer#2026"
        created = create_admin(
            name="Trainer One",
            email=email,
            password=pw,
            role="SENIOR_REVIEWER",
            reason=f"test {self._tag}",
        )
        self.assertEqual(created["email"], email.lower())
        self.assertEqual(created["role"], "SENIOR_REVIEWER")
        self.assertEqual(created["status"], "ACTIVE")
        self.assertNotIn("password_hash", created)

        # Duplicate email rejected
        with self.assertRaises(DuplicateAdminError):
            create_admin(name="Dup", email=email, password=pw)

        # Valid login updates last_login_at
        authed = authenticate_admin(email.upper(), pw, ip="127.0.0.1")
        self.assertEqual(authed["id"], created["id"])
        self.assertIsNotNone(authed["last_login_at"])
        self.assertNotIn("password_hash", authed)

        # Wrong password rejected
        with self.assertRaises(InvalidCredentialsError):
            authenticate_admin(email, "WrongPassword#2026")

        # Unknown email rejected
        with self.assertRaises(InvalidCredentialsError):
            authenticate_admin(f"nobody@{self._domain}", pw)

        # Disabled account rejected even with valid password
        set_admin_status(email, "DISABLED", reason=f"disable {self._tag}")
        with self.assertRaises(AccountDisabledError):
            authenticate_admin(email, pw)

        # Re-enabling restores login
        set_admin_status(email, "ACTIVE", reason=f"enable {self._tag}")
        authed_again = authenticate_admin(email, pw)
        self.assertEqual(authed_again["status"], "ACTIVE")

    def test_auth_session_lifecycle_expiry_revocation_and_disable_cascade(self):
        email = f"session.admin@{self._domain}"
        admin = create_admin(
            name="Session Admin",
            email=email,
            password="SessionPassword#2026",
            role="REVIEWER",
            reason=f"session {self._tag}",
        )

        sess = create_auth_session(
            subject_type="ADMIN",
            subject_id=admin["id"],
            ttl_hours=4,
            ip="10.0.0.5",
            user_agent="UnitTest/1.0",
        )
        raw_token = sess["token"]
        self.assertTrue(len(raw_token) >= 32)

        # Verify raw token is NOT stored in DB (only SHA-256 hash)
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT token_hash FROM auth_sessions WHERE id = %s",
                    (sess["id"],),
                )
                stored_token_hash = cur.fetchone()[0]
        self.assertNotEqual(stored_token_hash, raw_token)
        self.assertEqual(stored_token_hash, hash_session_token(raw_token))

        # Validation succeeds for ADMIN, fails when expecting EDUCATOR
        validated = validate_auth_session(raw_token, expected_subject_type="ADMIN")
        self.assertIsNotNone(validated)
        self.assertEqual(validated["admin"]["id"], admin["id"])
        self.assertIsNone(
            validate_auth_session(raw_token, expected_subject_type="EDUCATOR")
        )

        # Explicit revocation invalidates token immediately
        self.assertTrue(revoke_auth_session(raw_token))
        self.assertFalse(revoke_auth_session(raw_token))
        self.assertIsNone(validate_auth_session(raw_token))

        # Expired session is rejected
        sess_exp = create_auth_session(subject_type="ADMIN", subject_id=admin["id"])
        with get_conn() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE auth_sessions SET expires_at = CURRENT_TIMESTAMP - interval '1 minute' "
                    "WHERE id = %s",
                    (sess_exp["id"],),
                )
            conn.commit()
        self.assertIsNone(validate_auth_session(sess_exp["token"]))

        # Disabling an admin cascades revocation to open sessions and blocks new sessions
        sess_live = create_auth_session(subject_type="ADMIN", subject_id=admin["id"])
        self.assertIsNotNone(validate_auth_session(sess_live["token"]))

        set_admin_status(email, "DISABLED", reason=f"cascade {self._tag}")
        self.assertIsNone(validate_auth_session(sess_live["token"]))
        with self.assertRaises(AccountDisabledError):
            create_auth_session(subject_type="ADMIN", subject_id=admin["id"])

        # Educator subject_type sessions also work cleanly
        ed_sess = create_auth_session(
            subject_type="EDUCATOR",
            subject_id=f"EMP_{self._tag}",
            ttl_hours=1,
        )
        ed_valid = validate_auth_session(ed_sess["token"], expected_subject_type="EDUCATOR")
        self.assertIsNotNone(ed_valid)
        self.assertIsNone(ed_valid["admin"])


class TestAppendOnlyAuditService(_AdminDBCleanupMixin, unittest.TestCase):
    def test_append_only_api_secret_redaction_filtering_and_db_trigger(self):
        # 1. Verify no update/delete helpers exist on services.audit
        for forbidden in ("update_audit_log", "delete_audit_log", "clear_audit_logs", "purge_audit_logs"):
            self.assertFalse(hasattr(audit, forbidden))

        email = f"auditor@{self._domain}"
        admin = create_admin(
            name="Lead Auditor",
            email=email,
            password="AuditPassword#2026",
            role="SUPERADMIN",
            reason=f"audit {self._tag}",
        )

        entry = record_admin_action(
            action="SESSION_COSIGNED",
            admin_id=admin["id"],
            admin_email=admin["email"],
            target_type="evaluation_session",
            target_id=f"SES_{self._tag}",
            before_state={"phase": "ESCALATED", "password_hash": "must-never-leak"},
            after_state={"phase": "CERTIFIED", "token": "secret-bearer"},
            reason=f"Approved after full video review ({self._tag})",
            ip="192.168.1.10",
        )
        self.assertEqual(entry["before_state"]["password_hash"], "[REDACTED]")
        self.assertEqual(entry["after_state"]["token"], "[REDACTED]")
        self.assertEqual(entry["after_state"]["phase"], "CERTIFIED")

        # 2. Filter audit logs by action and admin email/name/UUID
        logs_by_action = list_audit_logs(
            limit=20, action_filter="SESSION_COSIGNED", admin_filter=email
        )
        self.assertEqual(len(logs_by_action), 1)
        self.assertEqual(logs_by_action[0]["id"], entry["id"])
        self.assertEqual(logs_by_action[0]["admin_name"], "Lead Auditor")

        logs_by_uuid = list_audit_logs(
            limit=20, action_filter="SESSION_COSIGNED", admin_filter=admin["id"]
        )
        self.assertEqual(len(logs_by_uuid), 1)

        # 3. Verify PostgreSQL trigger blocks raw UPDATE and raw DELETE on admin_audit_log
        with get_conn() as conn:
            with conn.cursor() as cur:
                with self.assertRaises(psycopg2.Error) as up_ctx:
                    cur.execute(
                        "UPDATE admin_audit_log SET reason = 'tampered' WHERE id = %s",
                        (entry["id"],),
                    )
                self.assertIn("append-only", str(up_ctx.exception))
            conn.rollback()

        with get_conn() as conn:
            with conn.cursor() as cur:
                with self.assertRaises(psycopg2.Error) as del_ctx:
                    cur.execute(
                        "DELETE FROM admin_audit_log WHERE id = %s",
                        (entry["id"],),
                    )
                self.assertIn("append-only", str(del_ctx.exception))
            conn.rollback()


class TestManageAdminsCLI(_AdminDBCleanupMixin, unittest.TestCase):
    def _run_cli(self, *args: str, stdin_text: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(CLI_SCRIPT), *args],
            cwd=str(REPO_ROOT),
            input=stdin_text,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_cli_create_list_disable_enable_and_reset_password(self):
        email = f"cli.super@{self._domain}"

        # 1. create SUPERADMIN via --password-stdin (no hardcoded or argv credentials)
        r_create = self._run_cli(
            "create",
            "--email",
            email,
            "--name",
            "CLI Superadmin",
            "--role",
            "SUPERADMIN",
            "--password-stdin",
            "--reason",
            f"bootstrap {self._tag}",
            stdin_text="InitialSuperPass#2026\n",
        )
        self.assertEqual(r_create.returncode, 0, msg=r_create.stderr)
        self.assertIn(email, r_create.stdout)
        self.assertIn("SUPERADMIN", r_create.stdout)

        # 2. list prints email/role/status and never prints scrypt hash
        r_list = self._run_cli("list")
        self.assertEqual(r_list.returncode, 0, msg=r_list.stderr)
        self.assertIn(email, r_list.stdout)
        self.assertNotIn("scrypt$", r_list.stdout)

        # 3. disable blocks login
        r_dis = self._run_cli("disable", "--email", email, "--reason", f"dis {self._tag}")
        self.assertEqual(r_dis.returncode, 0, msg=r_dis.stderr)
        with self.assertRaises(AccountDisabledError):
            authenticate_admin(email, "InitialSuperPass#2026")

        # 4. enable restores login
        r_en = self._run_cli("enable", "--email", email, "--reason", f"en {self._tag}")
        self.assertEqual(r_en.returncode, 0, msg=r_en.stderr)
        self.assertEqual(
            authenticate_admin(email, "InitialSuperPass#2026")["role"],
            "SUPERADMIN",
        )

        # 5. reset-password rotates password and invalidates old password
        r_rst = self._run_cli(
            "reset-password",
            "--email",
            email,
            "--password-stdin",
            "--reason",
            f"rst {self._tag}",
            stdin_text="RotatedSuperPass#2027\n",
        )
        self.assertEqual(r_rst.returncode, 0, msg=r_rst.stderr)
        with self.assertRaises(InvalidCredentialsError):
            authenticate_admin(email, "InitialSuperPass#2026")
        self.assertEqual(
            authenticate_admin(email, "RotatedSuperPass#2027")["email"],
            email,
        )


if __name__ == "__main__":
    unittest.main()
