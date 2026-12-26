# services/admin_auth.py
"""
Named administrator authentication, scrypt password hashing, session lifecycle,
and role-based access helpers (Phase 0.3A).

Uses Python standard library `hashlib.scrypt` + `hmac.compare_digest` + `secrets`
with zero external cryptographic dependencies.
"""

import hashlib
import hmac
import os
import secrets
import uuid

import psycopg2
from psycopg2 import errors as pg_errors
from psycopg2.extras import RealDictCursor

from core.config import (
    ADMIN_ROLES,
    ADMIN_SESSION_TTL_HOURS,
    ADMIN_STATUSES,
    logger,
)
from core.database import get_conn
from services.audit import record_admin_action

AUTH_SUBJECT_TYPES = ("ADMIN", "EDUCATOR")

# OWASP strong interactive scrypt parameters
SCRYPT_N = 2**15  # 32768 (requires explicit maxmem > 32 MiB OpenSSL default)
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 64
SCRYPT_SALT_BYTES = 16

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 1024


# ── Exceptions ───────────────────────────────────────────────

class AdminAuthError(Exception):
    """Base error for administrator authentication and authorization failures."""


class PasswordPolicyError(AdminAuthError, ValueError):
    """Raised when a password violates length or format policy."""


class InvalidCredentialsError(AdminAuthError):
    """Raised when an email or password is invalid."""


class AccountDisabledError(AdminAuthError):
    """Raised when attempting to authenticate or mint a session for a disabled admin."""


class DuplicateAdminError(AdminAuthError):
    """Raised when creating an admin with an email that already exists."""


class AdminNotFoundError(AdminAuthError):
    """Raised when a referenced admin account does not exist."""


class PermissionDeniedError(AdminAuthError):
    """Raised when an admin lacks a required role or active account status."""


# ── Password Hashing (`hashlib.scrypt`) ──────────────────────

def _scrypt_maxmem(n: int, r: int, p: int) -> int:
    """
    Calculate safe explicit OpenSSL `maxmem` budget in bytes (`>= 64 MiB`),
    preventing OpenSSL's 32 MiB default limit error when `n >= 2**15`.
    """
    return max(64 * 1024 * 1024, 256 * int(n) * int(r) * int(p))


def hash_password(
    password: str,
    *,
    n: int = SCRYPT_N,
    r: int = SCRYPT_R,
    p: int = SCRYPT_P,
) -> str:
    """
    Hash `password` with `hashlib.scrypt` and a random 16-byte CSPRNG salt.
    Format: `scrypt$<n>$<r>$<p>$<salt_hex>$<dk_hex>`
    """
    if not isinstance(password, str) or len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    if len(password) > MAX_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Password must not exceed {MAX_PASSWORD_LENGTH} characters."
        )
    if n < 2**14 or (n & (n - 1)) != 0:
        raise ValueError("scrypt parameter `n` must be a power of two >= 16384.")
    if r < 1 or p < 1:
        raise ValueError("scrypt parameters `r` and `p` must be positive integers.")

    salt = os.urandom(SCRYPT_SALT_BYTES)
    dk = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=n,
        r=r,
        p=p,
        maxmem=_scrypt_maxmem(n, r, p),
        dklen=SCRYPT_DKLEN,
    )
    return f"scrypt${n}${r}${p}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """
    Constant-time verification of `password` against a `scrypt$n$r$p$salt$dk` hash.
    Returns `False` on any mismatch or malformed hash without raising.
    """
    if not isinstance(password, str) or not isinstance(stored_hash, str):
        return False
    if not password or len(password) > MAX_PASSWORD_LENGTH:
        return False

    parts = stored_hash.split("$")
    if len(parts) != 6 or parts[0] != "scrypt":
        return False

    try:
        n = int(parts[1])
        r = int(parts[2])
        p = int(parts[3])
        salt = bytes.fromhex(parts[4])
        expected_dk = bytes.fromhex(parts[5])
    except ValueError:
        return False

    # Bound work parameters against untrusted/corrupted hash strings
    if (
        n < 2
        or n > 2**20
        or (n & (n - 1)) != 0
        or r < 1
        or r > 32
        or p < 1
        or p > 16
        or len(salt) < SCRYPT_SALT_BYTES
        or len(expected_dk) < 32
    ):
        return False

    try:
        candidate_dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=_scrypt_maxmem(n, r, p),
            dklen=len(expected_dk),
        )
    except ValueError:
        return False

    return hmac.compare_digest(candidate_dk, expected_dk)


# Precomputed dummy hash so unknown-email login rejections take identical scrypt time
_DUMMY_PASSWORD_HASH = hash_password(" dummy-constant-time-pad-password ")


# ── Helpers & Sanitization ───────────────────────────────────

def normalize_email(email: str) -> str:
    cleaned = (email or "").strip().lower()
    if not cleaned or "@" not in cleaned or cleaned.startswith("@") or cleaned.endswith("@"):
        raise ValueError(f"Invalid email address: {email!r}")
    return cleaned


def _public_admin(row: dict | None) -> dict | None:
    """Return an admin dict stripped of `password_hash`."""
    if not row:
        return None
    return {
        "id": str(row["id"]),
        "name": row["name"],
        "email": row["email"],
        "role": row["role"],
        "status": row["status"],
        "created_at": row.get("created_at"),
        "last_login_at": row.get("last_login_at"),
    }


def hash_session_token(raw_token: str) -> str:
    """Hash a raw bearer session token with SHA-256 before database storage/lookup."""
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


# ── Role & Permission Helpers ────────────────────────────────

def has_role(admin: dict | None, *allowed_roles: str) -> bool:
    """Return True if `admin` is an `ACTIVE` admin whose `role` is in `allowed_roles`."""
    if not isinstance(admin, dict):
        return False
    if admin.get("status") != "ACTIVE":
        return False
    return admin.get("role") in set(allowed_roles)


def require_role(admin: dict | None, *allowed_roles: str) -> dict:
    """
    Assert that `admin` is active and holds one of `allowed_roles`.
    Returns `admin` on success or raises `PermissionDeniedError`.
    """
    if not isinstance(admin, dict) or not admin.get("id"):
        raise PermissionDeniedError("Authentication required.")
    if admin.get("status") != "ACTIVE":
        raise PermissionDeniedError("Administrator account is disabled.")
    if allowed_roles and admin.get("role") not in set(allowed_roles):
        allowed_str = ", ".join(allowed_roles)
        raise PermissionDeniedError(
            f"Role '{admin.get('role')}' does not have permission (requires: {allowed_str})."
        )
    return admin


def is_superadmin(admin: dict | None) -> bool:
    return has_role(admin, "SUPERADMIN")


def can_review_sessions(admin: dict | None) -> bool:
    return has_role(admin, "REVIEWER", "SENIOR_REVIEWER", "SUPERADMIN")


def can_approve_policy_exception(admin: dict | None) -> bool:
    return has_role(admin, "SENIOR_REVIEWER", "SUPERADMIN")


def can_edit_content(admin: dict | None) -> bool:
    return has_role(admin, "CONTENT_EDITOR", "SUPERADMIN")


def can_view_audit_logs(admin: dict | None) -> bool:
    return has_role(admin, "SENIOR_REVIEWER", "SUPERADMIN")


def has_any_active_admin() -> bool:
    """Return True if at least one ACTIVE administrator account exists."""
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM admins WHERE status = 'ACTIVE' LIMIT 1")
            return cur.fetchone() is not None


# ── Admin CRUD & Lifecycle (Used by CLI & Superadmin Ops) ────

def get_admin_by_email(email: str) -> dict | None:
    norm_email = normalize_email(email)
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, name, email, role, status, created_at, last_login_at "
                "FROM admins WHERE email = %s",
                (norm_email,),
            )
            row = cur.fetchone()
    return _public_admin(row)


def get_admin_by_id(admin_id: str) -> dict | None:
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, name, email, role, status, created_at, last_login_at "
                "FROM admins WHERE id = %s",
                (str(admin_id),),
            )
            row = cur.fetchone()
    return _public_admin(row)


def list_admins() -> list[dict]:
    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, name, email, role, status, created_at, last_login_at "
                "FROM admins ORDER BY created_at ASC, email ASC"
            )
            rows = cur.fetchall()
    return [_public_admin(r) for r in rows]


def create_admin(
    *,
    name: str,
    email: str,
    password: str,
    role: str = "REVIEWER",
    status: str = "ACTIVE",
    actor_admin_id: str | None = None,
    actor_email: str | None = None,
    reason: str | None = None,
) -> dict:
    """Create a named administrator account and append an `ADMIN_CREATED` audit entry."""
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError("Administrator `name` is required.")

    norm_email = normalize_email(email)
    clean_role = (role or "").strip().upper()
    if clean_role not in ADMIN_ROLES:
        raise ValueError(f"Invalid admin role '{role}'. Must be one of {ADMIN_ROLES}.")

    clean_status = (status or "").strip().upper()
    if clean_status not in ADMIN_STATUSES:
        raise ValueError(
            f"Invalid admin status '{status}'. Must be one of {ADMIN_STATUSES}."
        )

    pw_hash = hash_password(password)
    admin_id = str(uuid.uuid4())

    with get_conn() as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    INSERT INTO admins (id, name, email, password_hash, role, status)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id, name, email, role, status, created_at, last_login_at
                    """,
                    (admin_id, clean_name, norm_email, pw_hash, clean_role, clean_status),
                )
                created = _public_admin(cur.fetchone())

                record_admin_action(
                    action="ADMIN_CREATED",
                    admin_id=actor_admin_id,
                    admin_email=actor_email or "cli:manage_admins",
                    target_type="admin",
                    target_id=created["id"],
                    before_state=None,
                    after_state=created,
                    reason=reason or f"Created admin {norm_email} ({clean_role})",
                    cur=cur,
                )
            conn.commit()
        except pg_errors.UniqueViolation as exc:
            conn.rollback()
            raise DuplicateAdminError(
                f"An administrator with email '{norm_email}' already exists."
            ) from exc

    logger.info(f"services.admin_auth - Created admin {norm_email} ({clean_role})")
    return created


def set_admin_status(
    email: str,
    status: str,
    *,
    actor_admin_id: str | None = None,
    actor_email: str | None = None,
    reason: str | None = None,
) -> dict:
    """
    Enable or disable an admin account. Disabling immediately revokes all active
    `auth_sessions` for that admin in the same transaction.
    """
    norm_email = normalize_email(email)
    clean_status = (status or "").strip().upper()
    if clean_status not in ADMIN_STATUSES:
        raise ValueError(
            f"Invalid admin status '{status}'. Must be one of {ADMIN_STATUSES}."
        )

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, name, email, role, status, created_at, last_login_at "
                "FROM admins WHERE email = %s FOR UPDATE",
                (norm_email,),
            )
            existing = cur.fetchone()
            if not existing:
                raise AdminNotFoundError(f"No administrator found with email '{norm_email}'.")

            before = _public_admin(existing)
            cur.execute(
                """
                UPDATE admins
                SET status = %s
                WHERE id = %s
                RETURNING id, name, email, role, status, created_at, last_login_at
                """,
                (clean_status, existing["id"]),
            )
            after = _public_admin(cur.fetchone())

            revoked_count = 0
            if clean_status == "DISABLED":
                cur.execute(
                    """
                    UPDATE auth_sessions
                    SET revoked_at = CURRENT_TIMESTAMP
                    WHERE subject_type = 'ADMIN'
                      AND subject_id = %s
                      AND revoked_at IS NULL
                    """,
                    (str(existing["id"]),),
                )
                revoked_count = cur.rowcount

            audit_action = "ADMIN_DISABLED" if clean_status == "DISABLED" else "ADMIN_ENABLED"
            record_admin_action(
                action=audit_action,
                admin_id=actor_admin_id,
                admin_email=actor_email or "cli:manage_admins",
                target_type="admin",
                target_id=after["id"],
                before_state=before,
                after_state={**after, "revoked_sessions": revoked_count},
                reason=reason or f"Set status to {clean_status}",
                cur=cur,
            )
        conn.commit()

    logger.info(
        f"services.admin_auth - Set admin {norm_email} status={clean_status} (revoked_sessions={revoked_count})"
    )
    return after


def reset_admin_password(
    email: str,
    new_password: str,
    *,
    actor_admin_id: str | None = None,
    actor_email: str | None = None,
    reason: str | None = None,
    revoke_existing_sessions: bool = True,
) -> dict:
    """Update an admin's password hash, revoke open sessions, and record an audit row."""
    norm_email = normalize_email(email)
    new_hash = hash_password(new_password)

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, name, email, role, status, created_at, last_login_at "
                "FROM admins WHERE email = %s FOR UPDATE",
                (norm_email,),
            )
            existing = cur.fetchone()
            if not existing:
                raise AdminNotFoundError(f"No administrator found with email '{norm_email}'.")

            cur.execute(
                "UPDATE admins SET password_hash = %s WHERE id = %s",
                (new_hash, existing["id"]),
            )

            revoked_count = 0
            if revoke_existing_sessions:
                cur.execute(
                    """
                    UPDATE auth_sessions
                    SET revoked_at = CURRENT_TIMESTAMP
                    WHERE subject_type = 'ADMIN'
                      AND subject_id = %s
                      AND revoked_at IS NULL
                    """,
                    (str(existing["id"]),),
                )
                revoked_count = cur.rowcount

            admin_public = _public_admin(existing)
            record_admin_action(
                action="ADMIN_PASSWORD_RESET",
                admin_id=actor_admin_id,
                admin_email=actor_email or "cli:manage_admins",
                target_type="admin",
                target_id=admin_public["id"],
                before_state=None,
                after_state={"email": norm_email, "revoked_sessions": revoked_count},
                reason=reason or "Password reset",
                cur=cur,
            )
        conn.commit()

    logger.info(
        f"services.admin_auth - Reset password for {norm_email} (revoked_sessions={revoked_count})"
    )
    return admin_public


# ── Authentication & Session Tokens ──────────────────────────

def authenticate_admin(
    email: str,
    password: str,
    *,
    ip: str | None = None,
) -> dict:
    """
    Verify admin credentials and active status, update `last_login_at`,
    record an audit event, and return the public admin dict.
    """
    try:
        norm_email = normalize_email(email)
    except ValueError as exc:
        verify_password(password or "", _DUMMY_PASSWORD_HASH)
        raw_email = (email or "").strip()[:120] or None
        record_admin_action(
            action="LOGIN_FAILED",
            admin_id=None,
            admin_email=raw_email,
            target_type="admin",
            target_id=raw_email,
            reason="invalid_email_format",
            ip=ip,
        )
        raise InvalidCredentialsError("Invalid email or password.") from exc

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, name, email, password_hash, role, status, created_at, last_login_at "
                "FROM admins WHERE email = %s",
                (norm_email,),
            )
            row = cur.fetchone()

    if not row:
        verify_password(password or "", _DUMMY_PASSWORD_HASH)
        record_admin_action(
            action="LOGIN_FAILED",
            admin_id=None,
            admin_email=norm_email,
            target_type="admin",
            target_id=norm_email,
            reason="unknown_email",
            ip=ip,
        )
        raise InvalidCredentialsError("Invalid email or password.")

    if not verify_password(password or "", row["password_hash"]):
        record_admin_action(
            action="LOGIN_FAILED",
            admin_id=str(row["id"]),
            admin_email=row["email"],
            target_type="admin",
            target_id=str(row["id"]),
            reason="invalid_password",
            ip=ip,
        )
        raise InvalidCredentialsError("Invalid email or password.")

    if row["status"] != "ACTIVE":
        record_admin_action(
            action="LOGIN_FAILED",
            admin_id=str(row["id"]),
            admin_email=row["email"],
            target_type="admin",
            target_id=str(row["id"]),
            reason="account_disabled",
            ip=ip,
        )
        raise AccountDisabledError("This administrator account is disabled.")

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                UPDATE admins
                SET last_login_at = CURRENT_TIMESTAMP
                WHERE id = %s
                RETURNING id, name, email, role, status, created_at, last_login_at
                """,
                (row["id"],),
            )
            updated_admin = _public_admin(cur.fetchone())

            record_admin_action(
                action="LOGIN_SUCCESS",
                admin_id=updated_admin["id"],
                admin_email=updated_admin["email"],
                target_type="admin",
                target_id=updated_admin["id"],
                after_state={
                    "email": updated_admin["email"],
                    "role": updated_admin["role"],
                },
                reason="Administrator signed in",
                ip=ip,
                cur=cur,
            )
        conn.commit()

    return updated_admin


def create_auth_session(
    *,
    subject_type: str,
    subject_id: str,
    ttl_hours: float = ADMIN_SESSION_TTL_HOURS,
    ip: str | None = None,
    user_agent: str | None = None,
) -> dict:
    """
    Create a database-backed `auth_sessions` record storing only SHA-256(`raw_token`).
    Returns a dict including `"token"` (the raw token to hand to the client once).
    """
    clean_type = (subject_type or "").strip().upper()
    if clean_type not in AUTH_SUBJECT_TYPES:
        raise ValueError(
            f"Invalid `subject_type` {subject_type!r}. Must be one of {AUTH_SUBJECT_TYPES}."
        )

    clean_subject_id = str(subject_id or "").strip()
    if not clean_subject_id:
        raise ValueError("`subject_id` is required.")

    ttl_seconds = float(ttl_hours) * 3600.0
    if ttl_seconds <= 0:
        raise ValueError("`ttl_hours` must be positive.")

    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_session_token(raw_token)
    session_id = str(uuid.uuid4())

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if clean_type == "ADMIN":
                cur.execute(
                    "SELECT id, status FROM admins WHERE id = %s",
                    (clean_subject_id,),
                )
                arow = cur.fetchone()
                if not arow:
                    raise AdminNotFoundError(
                        f"Administrator '{clean_subject_id}' does not exist."
                    )
                if arow["status"] != "ACTIVE":
                    raise AccountDisabledError(
                        "Cannot create session for a disabled administrator account."
                    )

            cur.execute(
                """
                INSERT INTO auth_sessions (
                    id, subject_type, subject_id, token_hash,
                    expires_at, ip, user_agent
                )
                VALUES (
                    %s, %s, %s, %s,
                    CURRENT_TIMESTAMP + make_interval(secs => %s),
                    %s, %s
                )
                RETURNING id, subject_type, subject_id, created_at, expires_at, ip, user_agent
                """,
                (
                    session_id,
                    clean_type,
                    clean_subject_id,
                    token_hash,
                    ttl_seconds,
                    ip,
                    user_agent,
                ),
            )
            created = dict(cur.fetchone())
        conn.commit()

    return {
        "id": str(created["id"]),
        "token": raw_token,
        "subject_type": created["subject_type"],
        "subject_id": created["subject_id"],
        "created_at": created["created_at"],
        "expires_at": created["expires_at"],
        "ip": created["ip"],
        "user_agent": created["user_agent"],
    }


def validate_auth_session(
    raw_token: str,
    *,
    expected_subject_type: str | None = None,
) -> dict | None:
    """
    Validate a raw session token against `auth_sessions` (unrevoked, unexpired,
    and linked to an `ACTIVE` admin when `subject_type == 'ADMIN'`).
    Returns session + principal details, or `None` if invalid.
    """
    if not isinstance(raw_token, str) or not raw_token.strip():
        return None

    token_hash = hash_session_token(raw_token.strip())

    with get_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT s.id AS session_id,
                       s.subject_type,
                       s.subject_id,
                       s.created_at,
                       s.expires_at,
                       s.revoked_at,
                       s.ip,
                       s.user_agent,
                       (s.revoked_at IS NULL AND s.expires_at > CURRENT_TIMESTAMP) AS is_valid,
                       a.id AS admin_id,
                       a.name AS admin_name,
                       a.email AS admin_email,
                       a.role AS admin_role,
                       a.status AS admin_status,
                       a.created_at AS admin_created_at,
                       a.last_login_at AS admin_last_login_at
                FROM auth_sessions s
                LEFT JOIN admins a
                  ON s.subject_type = 'ADMIN'
                 AND a.id::text = s.subject_id
                WHERE s.token_hash = %s
                LIMIT 1
                """,
                (token_hash,),
            )
            row = cur.fetchone()

    if not row or not row["is_valid"]:
        return None

    if expected_subject_type and row["subject_type"] != expected_subject_type.upper():
        return None

    admin_obj = None
    if row["subject_type"] == "ADMIN":
        if not row["admin_id"] or row["admin_status"] != "ACTIVE":
            return None
        admin_obj = {
            "id": str(row["admin_id"]),
            "name": row["admin_name"],
            "email": row["admin_email"],
            "role": row["admin_role"],
            "status": row["admin_status"],
            "created_at": row["admin_created_at"],
            "last_login_at": row["admin_last_login_at"],
        }

    return {
        "session_id": str(row["session_id"]),
        "subject_type": row["subject_type"],
        "subject_id": row["subject_id"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "ip": row["ip"],
        "user_agent": row["user_agent"],
        "admin": admin_obj,
    }


def revoke_auth_session(raw_token: str) -> bool:
    """Revoke a session by its raw bearer token. Returns True if an active session was revoked."""
    if not isinstance(raw_token, str) or not raw_token.strip():
        return False

    token_hash = hash_session_token(raw_token.strip())
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE auth_sessions
                SET revoked_at = CURRENT_TIMESTAMP
                WHERE token_hash = %s
                  AND revoked_at IS NULL
                """,
                (token_hash,),
            )
            revoked = cur.rowcount == 1
        conn.commit()
    return revoked


def revoke_subject_sessions(subject_type: str, subject_id: str) -> int:
    """Revoke all currently unrevoked sessions for `(subject_type, subject_id)`."""
    clean_type = (subject_type or "").strip().upper()
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE auth_sessions
                SET revoked_at = CURRENT_TIMESTAMP
                WHERE subject_type = %s
                  AND subject_id = %s
                  AND revoked_at IS NULL
                """,
                (clean_type, str(subject_id)),
            )
            count = cur.rowcount
        conn.commit()
    return count


def logout_admin_session(
    raw_token: str | None,
    *,
    admin: dict | None = None,
    ip: str | None = None,
) -> bool:
    """
    Revoke an active admin `auth_session` and record a `LOGOUT` audit row in the
    same transaction. Returns True if an unrevoked session was revoked.
    """
    session_id = None
    resolved_admin = admin if isinstance(admin, dict) else None

    if isinstance(raw_token, str) and raw_token.strip():
        token_hash = hash_session_token(raw_token.strip())
        with get_conn() as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    SELECT s.id AS session_id,
                           s.revoked_at,
                           a.id AS admin_id,
                           a.email AS admin_email,
                           a.name AS admin_name,
                           a.role AS admin_role
                    FROM auth_sessions s
                    LEFT JOIN admins a
                      ON s.subject_type = 'ADMIN'
                     AND a.id::text = s.subject_id
                    WHERE s.token_hash = %s
                    FOR UPDATE OF s
                    """,
                    (token_hash,),
                )
                row = cur.fetchone()
                revoked = False
                if row:
                    session_id = str(row["session_id"])
                    if resolved_admin is None and row.get("admin_id"):
                        resolved_admin = {
                            "id": str(row["admin_id"]),
                            "email": row.get("admin_email"),
                            "name": row.get("admin_name"),
                            "role": row.get("admin_role"),
                        }
                    if row["revoked_at"] is None:
                        cur.execute(
                            "UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP WHERE id = %s",
                            (session_id,),
                        )
                        revoked = cur.rowcount == 1

                if resolved_admin and resolved_admin.get("id"):
                    record_admin_action(
                        action="LOGOUT",
                        admin_id=str(resolved_admin["id"]),
                        admin_email=resolved_admin.get("email"),
                        target_type="auth_session",
                        target_id=session_id,
                        after_state={"revoked": revoked},
                        reason="Administrator logged out",
                        ip=ip,
                        cur=cur,
                    )
            conn.commit()
        return revoked

    if resolved_admin and resolved_admin.get("id"):
        record_admin_action(
            action="LOGOUT",
            admin_id=str(resolved_admin["id"]),
            admin_email=resolved_admin.get("email"),
            target_type="auth_session",
            target_id=None,
            after_state={"revoked": False},
            reason="Administrator logged out",
            ip=ip,
        )
    return False
