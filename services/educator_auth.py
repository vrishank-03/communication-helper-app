# services/educator_auth.py
"""
Educator authentication for the OLL Evaluation Portal (Phase 0.4).

- Signed LMS SSO handoff: stdlib-only HS256 JWT signer/verifier (`hmac`, `hashlib`,
  `base64`, `json`) with strict `alg` pinning, constant-time signature checks,
  bounded TTL, clock-skew tolerance, and single-use `jti` replay protection.
- Just-In-Time (JIT) educator sync from verified LMS claims (never un-suspends).
- Roster-only LOCAL_DEV sign-in (zero self-registration).
- Database-backed educator sessions in the shared `auth_sessions` table
  (`subject_type = 'EDUCATOR'`, SHA-256 token hashes only), re-checked against
  `educators.status` on every validation so suspension evicts live sessions.
- Roster management: upsert, CSV import, suspend / unsuspend.
"""

from __future__ import annotations

import base64
from contextlib import closing
import csv
from datetime import datetime
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import time
import uuid

from psycopg2 import errors as pg_errors
from psycopg2.extras import RealDictCursor

from core import config as _cfg
from core.config import logger
from core.database import get_conn
from services.admin_auth import hash_session_token, normalize_email
from services.audit import record_admin_action

BLOCKED_STATUSES = ("SUSPENDED", "ARCHIVED")
REQUIRED_SSO_ROLE = "TEACHER"
MAX_TOKEN_LENGTH = 8192
MAX_ID_LENGTH = 64

_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ID_DISALLOWED_RE = re.compile(r"[^A-Z0-9._@-]+")

_EDUCATOR_SELECT = """
    SELECT e.id, e.name, e.email, e.external_lms_id, e.phone, e.status,
           e.first_time_educator, e.onboarding_classes_completed,
           e.cohort_id::text AS cohort_id, c.name AS cohort_name,
           e.suspended_at, e.suspension_reason
    FROM educators e
    LEFT JOIN cohorts c ON c.id = e.cohort_id
"""


# ── Exceptions ───────────────────────────────────────────────

class EducatorAuthError(Exception):
    """Base class for educator authentication failures (message is user-safe)."""


class SSOConfigurationError(EducatorAuthError):
    """LMS SSO is not configured (missing `LMS_SSO_SECRET`) — fail closed."""


class InvalidSSOTokenError(EducatorAuthError):
    """Malformed, tampered, or claim-invalid LMS SSO token."""


class SSOTokenExpiredError(InvalidSSOTokenError):
    """LMS SSO token is expired (or not yet valid)."""


class SSOTokenReplayError(InvalidSSOTokenError):
    """LMS SSO token `jti` has already been consumed."""


class EducatorBlockedError(EducatorAuthError):
    """Educator account is SUSPENDED or ARCHIVED."""

    def __init__(self, message: str, *, status: str | None = None, reason: str | None = None):
        super().__init__(message)
        self.status = status
        self.reason = reason


class EducatorNotFoundError(EducatorAuthError):
    """Identifier does not match any pre-registered educator."""


class EducatorIdentityConflictError(EducatorAuthError):
    """Verified LMS identity conflicts with an existing roster record."""


class AuthModeError(EducatorAuthError):
    """Requested auth flow is not permitted in the active `EDUCATOR_AUTH_MODE`."""


# ── Config accessors (read at call time so tests / ops can override) ─

def get_educator_auth_mode() -> str:
    mode = str(getattr(_cfg, "EDUCATOR_AUTH_MODE", "") or "").strip().upper()
    if mode in _cfg.EDUCATOR_AUTH_MODES:
        return mode
    return "LMS_SSO" if get_lms_sso_secret() else "LOCAL_DEV"


def get_lms_sso_secret() -> str | None:
    secret = getattr(_cfg, "LMS_SSO_SECRET", None)
    if isinstance(secret, str) and secret.strip():
        return secret.strip()
    return None


def _require_secret(secret: str | None) -> bytes:
    resolved = secret.strip() if isinstance(secret, str) and secret.strip() else get_lms_sso_secret()
    if not resolved:
        raise SSOConfigurationError(
            "LMS single sign-on is not configured on this server (LMS_SSO_SECRET is missing)."
        )
    return resolved.encode("utf-8")


# ── Helpers ──────────────────────────────────────────────────

def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not isinstance(segment, str) or not segment or not _B64URL_RE.fullmatch(segment):
        raise InvalidSSOTokenError("Malformed sign-in token.")
    pad = -len(segment) % 4
    if pad == 3:
        raise InvalidSSOTokenError("Malformed sign-in token.")
    try:
        return base64.urlsafe_b64decode(segment + "=" * pad)
    except (ValueError, TypeError) as exc:
        raise InvalidSSOTokenError("Malformed sign-in token.") from exc


def _json_segment(segment: str) -> dict:
    try:
        obj = json.loads(_b64url_decode(segment).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise InvalidSSOTokenError("Malformed sign-in token.") from exc
    if not isinstance(obj, dict):
        raise InvalidSSOTokenError("Malformed sign-in token.")
    return obj


def sanitize_educator_id(value: str | None) -> str:
    """Normalize an educator/display ID: trimmed, uppercase, `[A-Z0-9._@-]`, max 64 chars."""
    cleaned = _ID_DISALLOWED_RE.sub("-", str(value or "").strip().upper()).strip("-")
    cleaned = cleaned[:MAX_ID_LENGTH].strip("-")
    if not cleaned:
        raise ValueError(f"Invalid educator ID: {value!r}")
    return cleaned


def _clean_optional_email(email) -> str | None:
    if email is None or (isinstance(email, str) and not email.strip()):
        return None
    if not isinstance(email, str):
        raise ValueError("Email must be a string.")
    return normalize_email(email)


def _iso(value):
    return value.isoformat() if isinstance(value, datetime) else value


def _public_educator(row) -> dict | None:
    if not row:
        return None
    return {
        "id": row["id"],
        "name": row["name"],
        "email": row.get("email"),
        "external_lms_id": row.get("external_lms_id"),
        "phone": row.get("phone"),
        "status": row.get("status"),
        "first_time_educator": bool(row.get("first_time_educator")),
        "onboarding_classes_completed": int(row.get("onboarding_classes_completed") or 0),
        "cohort_id": row.get("cohort_id"),
        "cohort_name": row.get("cohort_name"),
        "suspended_at": _iso(row.get("suspended_at")),
        "suspension_reason": row.get("suspension_reason"),
    }


def _is_blocked(row) -> bool:
    return row.get("status") in BLOCKED_STATUSES or row.get("suspended_at") is not None


def _raise_blocked(row) -> None:
    status = row.get("status") if row.get("status") in BLOCKED_STATUSES else "SUSPENDED"
    reason = row.get("suspension_reason")
    if status == "ARCHIVED":
        msg = "Your educator account has been archived and can no longer access evaluations."
    else:
        msg = "Your educator account is suspended."
    if reason:
        msg += f" Reason: {reason}"
    msg += " Please contact the OLL training team if you believe this is a mistake."
    raise EducatorBlockedError(msg, status=status, reason=reason)


def _fetch_educator(cur, where_sql: str, params: tuple, *, lock: bool = False):
    sql = _EDUCATOR_SELECT + " WHERE " + where_sql + " LIMIT 1"
    if lock:
        sql += " FOR UPDATE OF e"
    cur.execute(sql, params)
    return cur.fetchone()


def _insert_educator_session(cur, educator_id: str, ip, user_agent) -> dict:
    raw_token = secrets.token_urlsafe(32)
    ttl_seconds = float(_cfg.EDUCATOR_SESSION_TTL_HOURS) * 3600.0
    if ttl_seconds <= 0:
        raise ValueError("EDUCATOR_SESSION_TTL_HOURS must be positive.")

    ip = ip.strip()[:128] if isinstance(ip, str) and ip.strip() else None
    user_agent = user_agent.strip()[:512] if isinstance(user_agent, str) and user_agent.strip() else None

    cur.execute(
        """
        INSERT INTO auth_sessions (id, subject_type, subject_id, token_hash, expires_at, ip, user_agent)
        VALUES (%s, 'EDUCATOR', %s, %s, CURRENT_TIMESTAMP + make_interval(secs => %s), %s, %s)
        RETURNING id::text AS id, expires_at
        """,
        (
            str(uuid.uuid4()),
            educator_id,
            hash_session_token(raw_token),
            ttl_seconds,
            (ip or None),
            (str(user_agent)[:512] if user_agent else None),
        ),
    )
    row = cur.fetchone()
    return {"token": raw_token, "session_id": row["id"], "expires_at": row["expires_at"]}


# ── HS256 JWT (stdlib only) ──────────────────────────────────

def sign_lms_sso_token(claims: dict, secret: str | None = None) -> str:
    """Sign `claims` as a compact HS256 JWT. Fails closed when no secret is configured."""
    key = _require_secret(secret)
    header = {"alg": "HS256", "typ": "JWT"}
    h = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p = _b64url_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    sig = hmac.new(key, f"{h}.{p}".encode("ascii"), hashlib.sha256).digest()
    return f"{h}.{p}.{_b64url_encode(sig)}"


def build_lms_sso_claims(
    *,
    sub: str,
    name: str,
    email: str | None = None,
    educator_id: str | None = None,
    ttl_seconds: int = 300,
    now: int | None = None,
    jti: str | None = None,
    role: str = REQUIRED_SSO_ROLE,
) -> dict:
    iat = int(now if now is not None else time.time())
    claims = {
        "sub": str(sub),
        "name": str(name),
        "role": role,
        "iat": iat,
        "exp": iat + int(ttl_seconds),
        "jti": jti or uuid.uuid4().hex,
    }
    if email:
        claims["email"] = email
    if educator_id:
        claims["educator_id"] = educator_id
    return claims


def _require_str_claim(payload: dict, key: str, max_len: int = 255) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise InvalidSSOTokenError(f"Sign-in token is missing required claim '{key}'.")
    value = value.strip()
    if len(value) > max_len:
        raise InvalidSSOTokenError(f"Sign-in token claim '{key}' is too long.")
    return value


def _require_int_claim(payload: dict, key: str) -> int:
    value = payload.get(key)
    if type(value) is not int:  # rejects bool, float, str
        raise InvalidSSOTokenError(f"Sign-in token claim '{key}' must be an integer timestamp.")
    return value


def verify_lms_sso_token(
    raw_token: str,
    *,
    secret: str | None = None,
    now: int | None = None,
) -> dict:
    """
    Verify an LMS HS256 JWT and return normalized claims:
    `{sub, name, role, iat, exp, jti, email, educator_id}`.
    """
    key = _require_secret(secret)

    if not isinstance(raw_token, str) or not raw_token.strip():
        raise InvalidSSOTokenError("Sign-in token is missing.")
    token = raw_token.strip()
    if len(token) > MAX_TOKEN_LENGTH:
        raise InvalidSSOTokenError("Sign-in token is too large.")

    parts = token.split(".")
    if len(parts) != 3 or not all(parts):
        raise InvalidSSOTokenError("Malformed sign-in token.")
    h_seg, p_seg, s_seg = parts

    header = _json_segment(h_seg)
    if header.get("alg") != "HS256":
        raise InvalidSSOTokenError("Unsupported sign-in token algorithm (HS256 required).")
    if "typ" in header and str(header.get("typ")).upper() != "JWT":
        raise InvalidSSOTokenError("Unsupported sign-in token type.")
    if "crit" in header:
        raise InvalidSSOTokenError("Unsupported critical sign-in token header.")

    expected_sig = hmac.new(key, f"{h_seg}.{p_seg}".encode("ascii"), hashlib.sha256).digest()
    if not hmac.compare_digest(expected_sig, _b64url_decode(s_seg)):
        raise InvalidSSOTokenError("Sign-in token signature is invalid.")

    payload = _json_segment(p_seg)

    sub = _require_str_claim(payload, "sub")
    name = _require_str_claim(payload, "name", max_len=200)
    jti = _require_str_claim(payload, "jti")
    role = payload.get("role")
    if role != REQUIRED_SSO_ROLE:
        raise InvalidSSOTokenError("Sign-in token role is not permitted (TEACHER required).")
    iat = _require_int_claim(payload, "iat")
    exp = _require_int_claim(payload, "exp")

    current = int(now if now is not None else time.time())
    skew = int(_cfg.LMS_SSO_CLOCK_SKEW_SECONDS)
    max_ttl = int(_cfg.LMS_SSO_MAX_TTL_SECONDS)

    if exp <= iat:
        raise InvalidSSOTokenError("Sign-in token has an invalid lifetime.")
    if exp - iat > max_ttl:
        raise InvalidSSOTokenError(
            f"Sign-in token lifetime exceeds the maximum of {max_ttl} seconds."
        )
    if iat > current + skew:
        raise SSOTokenExpiredError("Sign-in token is not yet valid (check server clocks).")
    if "nbf" in payload:
        nbf = _require_int_claim(payload, "nbf")
        if nbf > current + skew:
            raise SSOTokenExpiredError("Sign-in token is not yet valid (check server clocks).")
    if current > exp + skew:
        raise SSOTokenExpiredError("Sign-in link has expired.")

    try:
        email = _clean_optional_email(payload.get("email"))
    except ValueError as exc:
        raise InvalidSSOTokenError("Sign-in token email claim is invalid.") from exc

    raw_ed_id = payload.get("educator_id")
    if raw_ed_id is not None and not isinstance(raw_ed_id, (str, int)):
        raise InvalidSSOTokenError("Sign-in token educator_id claim is invalid.")
    try:
        educator_id = sanitize_educator_id(raw_ed_id if raw_ed_id not in (None, "") else sub)
    except ValueError as exc:
        raise InvalidSSOTokenError("Sign-in token educator_id claim is invalid.") from exc

    return {
        "sub": sub,
        "name": name,
        "role": role,
        "iat": iat,
        "exp": exp,
        "jti": jti,
        "email": email,
        "educator_id": educator_id,
    }


# ── JIT sync & SSO exchange ──────────────────────────────────

def _jit_sync_educator(cur, claims: dict) -> dict:
    sub = claims["sub"]
    ed_id = claims["educator_id"]
    email = claims["email"]

    row = _fetch_educator(cur, "e.external_lms_id = %s", (sub,), lock=True)
    if row is None:
        row = _fetch_educator(cur, "e.id = %s", (ed_id,), lock=True)
        if row is not None and row.get("external_lms_id") not in (None, sub):
            raise EducatorIdentityConflictError(
                "This educator ID is already linked to a different LMS account. "
                "Please contact the OLL training team."
            )
    if row is None and email:
        row = _fetch_educator(cur, "lower(e.email) = lower(%s)", (email,), lock=True)
        if row is not None and row.get("external_lms_id") not in (None, sub):
            raise EducatorIdentityConflictError(
                "This email is already linked to a different LMS account. "
                "Please contact the OLL training team."
            )

    if row is not None:
        if _is_blocked(row):
            _raise_blocked(row)

        new_email = row.get("email")
        if email and (new_email or "").lower() != email:
            cur.execute(
                "SELECT 1 FROM educators WHERE lower(email) = lower(%s) AND id <> %s LIMIT 1",
                (email, row["id"]),
            )
            if cur.fetchone() is None:
                new_email = email
            else:
                logger.warning(
                    f"services.educator_auth - SSO email {email!r} already used by another "
                    f"educator; keeping existing email for {row['id']}"
                )
        cur.execute(
            """
            UPDATE educators
            SET name = %s, email = %s, external_lms_id = %s, status = 'ACTIVE'
            WHERE id = %s
            """,
            (claims["name"], new_email, sub, row["id"]),
        )
        educator_key = row["id"]
        logger.info(f"services.educator_auth - SSO JIT updated educator {educator_key}")
    else:
        cur.execute(
            """
            INSERT INTO educators (id, name, email, external_lms_id, status)
            VALUES (%s, %s, %s, %s, 'ACTIVE')
            """,
            (ed_id, claims["name"], email, sub),
        )
        educator_key = ed_id
        logger.info(f"services.educator_auth - SSO JIT created educator {educator_key}")

    return _public_educator(_fetch_educator(cur, "e.id = %s", (educator_key,)))


def exchange_lms_sso_token(
    raw_token: str,
    ip: str | None = None,
    user_agent: str | None = None,
    *,
    now: int | None = None,
) -> dict:
    """
    Verify an LMS SSO JWT, burn its `jti`, JIT-sync the educator, and mint an
    educator `auth_sessions` row. Returns `{token, session_id, expires_at, educator}`.
    """
    claims = verify_lms_sso_token(raw_token, now=now)

    with closing(get_conn()) as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    """
                    INSERT INTO sso_consumed_tokens (jti, subject_id, expires_at)
                    VALUES (%s, %s, to_timestamp(%s))
                    ON CONFLICT (jti) DO NOTHING
                    """,
                    (claims["jti"], claims["sub"], claims["exp"]),
                )
                if cur.rowcount != 1:
                    raise SSOTokenReplayError(
                        "This sign-in link has already been used. "
                        "Please open the evaluation again from the OLL LMS Teacher Portal."
                    )
                try:
                    educator = _jit_sync_educator(cur, claims)
                except (EducatorBlockedError, EducatorIdentityConflictError):
                    conn.commit()  # keep the jti burned; no educator changes were made
                    raise
                session = _insert_educator_session(cur, educator["id"], ip, user_agent)
            conn.commit()
        except pg_errors.UniqueViolation as exc:
            conn.rollback()
            raise EducatorIdentityConflictError(
                "Your educator profile could not be synchronized (duplicate identity). "
                "Please try again or contact the OLL training team."
            ) from exc
        except Exception:
            conn.rollback()
            raise

    logger.info(f"services.educator_auth - LMS SSO sign-in for educator {educator['id']}")
    return {**session, "educator": educator}


# ── LOCAL_DEV roster sign-in ─────────────────────────────────

def _lookup_by_identifier(cur, identifier: str, *, lock: bool = False):
    sql = (
        _EDUCATOR_SELECT
        + """
        WHERE e.id = %(v)s OR upper(e.id) = upper(%(v)s)
           OR e.external_lms_id = %(v)s OR lower(e.email) = lower(%(v)s)
        ORDER BY CASE
            WHEN e.id = %(v)s THEN 0
            WHEN e.external_lms_id = %(v)s THEN 1
            WHEN upper(e.id) = upper(%(v)s) THEN 2
            ELSE 3 END
        LIMIT 1
        """
    )
    if lock:
        sql += " FOR UPDATE OF e"
    cur.execute(sql, {"v": identifier})
    return cur.fetchone()


def authenticate_local_dev_educator(
    identifier: str,
    ip: str | None = None,
    user_agent: str | None = None,
) -> dict:
    """Roster-only sign-in by educator ID, LMS ID, or email (LOCAL_DEV mode only)."""
    if get_educator_auth_mode() != "LOCAL_DEV":
        raise AuthModeError(
            "Direct sign-in is disabled. Please open the evaluation from the OLL LMS Teacher Portal."
        )
    ident = str(identifier or "").strip()
    if not ident:
        raise EducatorNotFoundError("Please enter your Educator ID or email.")

    with closing(get_conn()) as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                row = _lookup_by_identifier(cur, ident, lock=True)
                if row is None:
                    raise EducatorNotFoundError(
                        "No registered educator matches that ID or email. "
                        "Please contact the OLL training team to be added to the roster."
                    )
                if _is_blocked(row):
                    _raise_blocked(row)
                if row["status"] == "INVITED":
                    cur.execute(
                        "UPDATE educators SET status = 'ACTIVE' WHERE id = %s", (row["id"],)
                    )
                session = _insert_educator_session(cur, row["id"], ip, user_agent)
                educator = _public_educator(_fetch_educator(cur, "e.id = %s", (row["id"],)))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    return {**session, "educator": educator}


# ── Session lifecycle ────────────────────────────────────────

def validate_educator_session(raw_token: str | None) -> dict | None:
    """Return `{session_id, expires_at, educator}` for a live session of an ACTIVE educator, else None."""
    if not isinstance(raw_token, str) or not raw_token.strip():
        return None
    with closing(get_conn()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT s.id::text AS session_id, s.expires_at,
                       e.id, e.name, e.email, e.external_lms_id, e.phone, e.status,
                       e.first_time_educator, e.onboarding_classes_completed,
                       e.cohort_id::text AS cohort_id, c.name AS cohort_name,
                       e.suspended_at, e.suspension_reason
                FROM auth_sessions s
                JOIN educators e ON e.id = s.subject_id
                LEFT JOIN cohorts c ON c.id = e.cohort_id
                WHERE s.token_hash = %s
                  AND s.subject_type = 'EDUCATOR'
                  AND s.revoked_at IS NULL
                  AND s.expires_at > CURRENT_TIMESTAMP
                  AND e.status = 'ACTIVE'
                  AND e.suspended_at IS NULL
                LIMIT 1
                """,
                (hash_session_token(raw_token.strip()),),
            )
            row = cur.fetchone()
    if not row:
        return None
    return {
        "session_id": row["session_id"],
        "expires_at": row["expires_at"],
        "educator": _public_educator(row),
    }


def logout_educator_session(raw_token: str | None) -> bool:
    """Revoke an educator session. Returns True if an active session was revoked."""
    if not isinstance(raw_token, str) or not raw_token.strip():
        return False
    with closing(get_conn()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP
                WHERE token_hash = %s AND subject_type = 'EDUCATOR' AND revoked_at IS NULL
                """,
                (hash_session_token(raw_token.strip()),),
            )
            revoked = cur.rowcount == 1
        conn.commit()
    return revoked


# ── Roster management ────────────────────────────────────────

def get_educator(educator_id: str) -> dict | None:
    with closing(get_conn()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            return _public_educator(_fetch_educator(cur, "e.id = %s", (str(educator_id).strip(),)))


def list_educators() -> list[dict]:
    with closing(get_conn()) as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(_EDUCATOR_SELECT + " ORDER BY e.id ASC")
            return [_public_educator(r) for r in cur.fetchall()]


def suspend_educator(
    educator_id: str,
    reason: str,
    *,
    actor_admin_id: str | None = None,
    actor_email: str | None = None,
) -> dict:
    """Suspend an educator and atomically revoke all of their active sessions."""
    clean_reason = (reason or "").strip()
    if not clean_reason:
        raise ValueError("A suspension reason is required.")
    ed_id = str(educator_id or "").strip()

    with closing(get_conn()) as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                before = _fetch_educator(cur, "e.id = %s", (ed_id,), lock=True)
                if before is None:
                    raise EducatorNotFoundError(f"No educator found with ID '{ed_id}'.")
                cur.execute(
                    """
                    UPDATE educators
                    SET status = 'SUSPENDED',
                        suspended_at = COALESCE(suspended_at, CURRENT_TIMESTAMP),
                        suspension_reason = %s
                    WHERE id = %s
                    """,
                    (clean_reason, ed_id),
                )
                cur.execute(
                    """
                    UPDATE auth_sessions SET revoked_at = CURRENT_TIMESTAMP
                    WHERE subject_type = 'EDUCATOR' AND subject_id = %s AND revoked_at IS NULL
                    """,
                    (ed_id,),
                )
                revoked = cur.rowcount
                after = _public_educator(_fetch_educator(cur, "e.id = %s", (ed_id,)))
                record_admin_action(
                    action="EDUCATOR_SUSPENDED",
                    admin_id=actor_admin_id,
                    admin_email=actor_email or "cli:manage_educators",
                    target_type="educator",
                    target_id=ed_id,
                    before_state=_public_educator(before),
                    after_state={**after, "revoked_sessions": revoked},
                    reason=clean_reason,
                    cur=cur,
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    logger.info(f"services.educator_auth - Suspended educator {ed_id} (revoked_sessions={revoked})")
    return {**after, "revoked_sessions": revoked}


def unsuspend_educator(
    educator_id: str,
    *,
    actor_admin_id: str | None = None,
    actor_email: str | None = None,
    reason: str | None = None,
) -> dict:
    """Restore a SUSPENDED educator to ACTIVE (ARCHIVED accounts are not restored)."""
    ed_id = str(educator_id or "").strip()
    with closing(get_conn()) as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                before = _fetch_educator(cur, "e.id = %s", (ed_id,), lock=True)
                if before is None:
                    raise EducatorNotFoundError(f"No educator found with ID '{ed_id}'.")
                if before["status"] == "ARCHIVED":
                    raise ValueError(f"Educator '{ed_id}' is ARCHIVED and cannot be unsuspended.")
                cur.execute(
                    """
                    UPDATE educators
                    SET status = 'ACTIVE', suspended_at = NULL, suspension_reason = NULL
                    WHERE id = %s
                    """,
                    (ed_id,),
                )
                after = _public_educator(_fetch_educator(cur, "e.id = %s", (ed_id,)))
                record_admin_action(
                    action="EDUCATOR_UNSUSPENDED",
                    admin_id=actor_admin_id,
                    admin_email=actor_email or "cli:manage_educators",
                    target_type="educator",
                    target_id=ed_id,
                    before_state=_public_educator(before),
                    after_state=after,
                    reason=reason or "Educator reinstated",
                    cur=cur,
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    logger.info(f"services.educator_auth - Unsuspended educator {ed_id}")
    return after


def _resolve_cohort_id(cur, cohort: str | None) -> str | None:
    name = (cohort or "").strip()
    if not name:
        return None
    cur.execute(
        "INSERT INTO cohorts (id, name) VALUES (%s, %s) ON CONFLICT (name) DO NOTHING",
        (str(uuid.uuid4()), name),
    )
    cur.execute("SELECT id::text AS id FROM cohorts WHERE name = %s", (name,))
    return cur.fetchone()["id"]


def _upsert_educator_cur(
    cur,
    educator_id: str,
    name: str,
    *,
    email: str | None = None,
    external_lms_id: str | None = None,
    phone: str | None = None,
    cohort: str | None = None,
    first_time_educator: bool | None = None,
) -> tuple[str, dict]:
    ed_id = sanitize_educator_id(educator_id)
    clean_name = (name or "").strip()
    if not clean_name:
        raise ValueError(f"Educator '{ed_id}' is missing a name.")

    desired: dict = {"name": clean_name}
    clean_email = _clean_optional_email(email)
    if clean_email:
        desired["email"] = clean_email
    if external_lms_id and str(external_lms_id).strip():
        desired["external_lms_id"] = str(external_lms_id).strip()
    if phone and str(phone).strip():
        desired["phone"] = str(phone).strip()
    if first_time_educator is not None:
        desired["first_time_educator"] = bool(first_time_educator)
    cohort_id = _resolve_cohort_id(cur, cohort)
    if cohort_id:
        desired["cohort_id"] = cohort_id

    existing = _fetch_educator(cur, "e.id = %s", (ed_id,), lock=True)
    if existing is None:
        cur.execute(
            """
            INSERT INTO educators (id, name, email, external_lms_id, phone,
                                   first_time_educator, cohort_id, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'INVITED')
            """,
            (
                ed_id,
                clean_name,
                desired.get("email"),
                desired.get("external_lms_id"),
                desired.get("phone"),
                bool(desired.get("first_time_educator", False)),
                desired.get("cohort_id"),
            ),
        )
        action = "created"
    else:
        changes = {k: v for k, v in desired.items() if existing.get(k) != v}
        if not changes:
            return "skipped", _public_educator(existing)
        set_sql = ", ".join(f"{k} = %s" for k in changes)  # keys are internal constants
        cur.execute(
            f"UPDATE educators SET {set_sql} WHERE id = %s",
            (*changes.values(), ed_id),
        )
        action = "updated"  # status (incl. SUSPENDED / ARCHIVED) is never touched here

    return action, _public_educator(_fetch_educator(cur, "e.id = %s", (ed_id,)))


def upsert_educator(
    educator_id: str,
    name: str,
    *,
    email: str | None = None,
    external_lms_id: str | None = None,
    phone: str | None = None,
    cohort: str | None = None,
    first_time_educator: bool | None = None,
) -> tuple[str, dict]:
    """
    Idempotently add or update a roster educator. New rows start as `INVITED`;
    existing statuses are preserved. Returns `(action, educator)` where action is
    `created`, `updated`, or `skipped`.
    """
    with closing(get_conn()) as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                result = _upsert_educator_cur(
                    cur,
                    educator_id,
                    name,
                    email=email,
                    external_lms_id=external_lms_id,
                    phone=phone,
                    cohort=cohort,
                    first_time_educator=first_time_educator,
                )
            conn.commit()
        except pg_errors.UniqueViolation as exc:
            conn.rollback()
            raise ValueError(
                f"Email or LMS ID for educator '{educator_id}' is already used by another educator."
            ) from exc
        except Exception:
            conn.rollback()
            raise
    return result


_CSV_ALIASES = {
    "id": ("id", "educator_id"),
    "name": ("name", "full_name"),
    "email": ("email",),
    "lms_id": ("lms_id", "external_lms_id"),
    "phone": ("phone",),
    "cohort": ("cohort", "cohort_name"),
    "first_time": ("first_time", "first_time_educator"),
}
_TRUTHY = {"1", "true", "yes", "y", "t"}
_FALSY = {"0", "false", "no", "n", "f", ""}


def _csv_value(row: dict, field: str) -> str | None:
    for alias in _CSV_ALIASES[field]:
        if alias in row and row[alias] is not None:
            return str(row[alias]).strip()
    return None


def import_educators_from_csv(csv_path, dry_run: bool = False) -> dict:
    """
    Import a roster CSV (columns: id, name, email, lms_id, phone, cohort, first_time).
    Auto-creates cohorts; idempotent. With `dry_run=True` everything is rolled back.
    Returns `{created, updated, skipped, errors, error_details, dry_run}`.
    """
    path = Path(csv_path)
    summary = {"created": 0, "updated": 0, "skipped": 0, "errors": 0, "error_details": [], "dry_run": bool(dry_run)}

    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        rows = [
            {str(k or "").strip().lower(): v for k, v in r.items()}
            for r in reader
        ]

    with closing(get_conn()) as conn:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                for line_no, row in enumerate(rows, start=2):
                    cur.execute("SAVEPOINT roster_row")
                    try:
                        ft_raw = (_csv_value(row, "first_time") or "").lower()
                        if ft_raw not in _TRUTHY | _FALSY:
                            raise ValueError(f"invalid first_time value {ft_raw!r}")
                        first_time = True if ft_raw in _TRUTHY else (False if ft_raw else None)
                        ed_id = _csv_value(row, "id")
                        if not ed_id:
                            raise ValueError("missing id")
                        action, _ = _upsert_educator_cur(
                            cur,
                            ed_id,
                            _csv_value(row, "name") or "",
                            email=_csv_value(row, "email"),
                            external_lms_id=_csv_value(row, "lms_id"),
                            phone=_csv_value(row, "phone"),
                            cohort=_csv_value(row, "cohort"),
                            first_time_educator=first_time,
                        )
                        cur.execute("RELEASE SAVEPOINT roster_row")
                        summary[action] += 1
                    except (ValueError, pg_errors.UniqueViolation, pg_errors.CheckViolation) as exc:
                        cur.execute("ROLLBACK TO SAVEPOINT roster_row")
                        summary["errors"] += 1
                        detail = (
                            "email or LMS ID already used by another educator"
                            if isinstance(exc, pg_errors.UniqueViolation)
                            else str(exc).strip()
                        )
                        summary["error_details"].append(f"line {line_no}: {detail}")
            if dry_run:
                conn.rollback()
            else:
                conn.commit()
        except Exception:
            conn.rollback()
            raise

    logger.info(f"services.educator_auth - Roster import {path.name}: {summary}")
    return summary
