# core/config.py
import os
import logging
import tomllib
from pathlib import Path

# ---------------------------------------------------------
# 1. ATOMIC LOGGING SETUP
# ---------------------------------------------------------
logging.basicConfig(
    level=logging.DEBUG,
    format='%(asctime)s | %(levelname)-8s | %(module)-12s | %(funcName)-20s | %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
logger = logging.getLogger("educator_eval")
logger.debug("core.config - Logger initialized. Starting configuration load.")

# ---------------------------------------------------------
# 2. SAFE CONFIGURATION LOADER 
# ---------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
SECRETS_PATH = BASE_DIR / ".streamlit" / "secrets.toml"

config_data = {}
if SECRETS_PATH.exists():
    try:
        with open(SECRETS_PATH, "rb") as f:
            config_data = tomllib.load(f)
    except Exception as e:
        logger.error(f"core.config - CRITICAL FAILURE parsing secrets.toml: {e}")

def get_config(key, default=None):
    if key in os.environ:
        return os.environ[key]
    if key in config_data:
        return config_data[key]
    return default


def _get_bool(key: str, default: bool = False) -> bool:
    raw = get_config(key, None)
    if raw is None:
        return bool(default)
    if isinstance(raw, bool):
        return raw
    val = str(raw).strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off", ""}:
        return False
    return bool(default)


def _get_int(key: str, default: int) -> int:
    raw = get_config(key, None)
    if raw is None or str(raw).strip() == "":
        return int(default)
    return int(raw)


def _get_float(key: str, default: float) -> float:
    raw = get_config(key, None)
    if raw is None or str(raw).strip() == "":
        return float(default)
    return float(raw)

# ---------------------------------------------------------
# 3. DATABASE & SECRETS SETTINGS
# ---------------------------------------------------------
DB_USER = get_config("DB_USER", "postgres")
DB_PASS = get_config("DB_PASS", "postgres") 
DB_HOST = get_config("DB_HOST", "localhost")
DB_PORT = get_config("DB_PORT", "5432")
DB_NAME = get_config("DB_NAME", "oll_eval")

DATABASE_URL = get_config(
    "DATABASE_URL",
    f"postgresql://{DB_USER}:{DB_PASS}@{DB_HOST}:{DB_PORT}/{DB_NAME}",
)
REDIS_URL = get_config("REDIS_URL", "redis://localhost:6379/0")
CELERY_BROKER_URL = get_config("CELERY_BROKER_URL", "redis://localhost:6380/0")
GEMINI_API_KEY = get_config("GEMINI_API_KEY", "")

# ---------------------------------------------------------
# 4. ORIGINAL APPLICATION CONSTANTS (PRESERVED)
# ---------------------------------------------------------
# ── Evaluation Flow ──────────────────────────────────────────
MAX_ROUNDS = 2                # max follow-up rounds before forced decision
MAX_TOTAL_VIDEOS = 8          # global cap on video submissions per session
ESCALATION_STREAK = 3         # consecutive INSUFFICIENT answers → escalate
WEEKLY_EVAL_LIMIT = 2         # max evaluations per educator per rolling window
LIMIT_WINDOW_DAYS = 7         # rolling window size in days

# ── Content Gates ────────────────────────────────────────────
MIN_WORDS_INITIAL = 15        # minimum transcript words for initial video
MIN_WORDS_FOLLOWUP = 8        # minimum transcript words for follow-up video

# ── Fallback ─────────────────────────────────────────────────
FALLBACK_QUESTION = (
    "Show us how you would handle this live: pick the trickiest "
    "moment in the scenario and demonstrate exactly what you would "
    "say and do next, as if the students were in front of you."
)

# ── Gemini Model Cascade ────────────────────────────────────
MODEL_CHAIN = [
    "gemini-3.8-flash",
    "gemini-3.7-flash",
    "gemini-3.6-flash",
    "gemini-3.5-flash-lite",
]

FAILSAFE_MODEL = MODEL_CHAIN[-1]

# ── Upstream resilience & Worker / UI Timeout Alignment (Phase 0.5) ──
VIDEO_REQUEST_TIMEOUT_MS = 150_000   # per transcription request (video input)
TEXT_REQUEST_TIMEOUT_MS = 60_000     # per text-only grading / moderation request
MODEL_CASCADE_PASSES = 2             # passes over MODEL_CHAIN inside one call
MODEL_CALL_DEADLINE_S = 480          # hard wall-clock budget for one call_model()
MODEL_COOLDOWN_SECONDS = 90          # skip a model for this long after a 429/503/timeout
UPLOAD_TIMEOUT_S = _get_int("UPLOAD_TIMEOUT_S", 180)
UPLOAD_POLL_S = _get_int("UPLOAD_POLL_S", 3)
UPLOAD_MAX_WAIT_S = UPLOAD_TIMEOUT_S # alias preserved for backward compatibility

# Single source of truth for job wall-clock deadline, Celery soft/hard limits,
# lease TTL/heartbeat, and Streamlit UI polling thresholds.
JOB_DEADLINE_S = _get_int("JOB_DEADLINE_S", 900)
CELERY_TASK_SOFT_TIME_LIMIT_S = max(
    JOB_DEADLINE_S + 30,
    _get_int("CELERY_TASK_SOFT_TIME_LIMIT_S", JOB_DEADLINE_S + 60),
)
CELERY_TASK_TIME_LIMIT_S = max(
    CELERY_TASK_SOFT_TIME_LIMIT_S + 30,
    _get_int("CELERY_TASK_TIME_LIMIT_S", CELERY_TASK_SOFT_TIME_LIMIT_S + 60),
)
CELERY_VISIBILITY_TIMEOUT_S = max(
    CELERY_TASK_TIME_LIMIT_S * 2,
    _get_int("CELERY_VISIBILITY_TIMEOUT_S", 7200),
)

# When every model is overloaded the job is re-queued instead of failing.
# One entry per deferred retry (seconds) -> ~40 minutes of automatic recovery.
DEFERRED_RETRY_SCHEDULE = (60, 180, 420, 900, 1200)
EDUCATOR_SELF_RETRY_LIMIT = 3        # "Retry evaluation" clicks allowed per session
PROCESSING_STALE_SECONDS = _get_int("PROCESSING_STALE_SECONDS", CELERY_TASK_TIME_LIMIT_S)
JOB_QUEUE_LEASE_SECONDS = _get_int("JOB_QUEUE_LEASE_SECONDS", 120)
JOB_RUNNING_LEASE_SECONDS = _get_int("JOB_RUNNING_LEASE_SECONDS", 90)
JOB_HEARTBEAT_SECONDS = _get_int("JOB_HEARTBEAT_SECONDS", 25)
JOB_MAX_LEASE_RECOVERIES = _get_int("JOB_MAX_LEASE_RECOVERIES", 1)
UI_POLL_INTERVAL_SECONDS = _get_int("UI_POLL_INTERVAL_SECONDS", 3)
UI_LONG_RUNNING_NOTICE_SECONDS = _get_int("UI_LONG_RUNNING_NOTICE_SECONDS", 180)
UI_EXPIRED_LEASE_GRACE_SECONDS = _get_int("UI_EXPIRED_LEASE_GRACE_SECONDS", 15)
RETAINED_VIDEO_DIR = BASE_DIR / "data" / "retained_videos"

# ── Storage Abstraction & Media Preflight (Phase 0.5) ────────
STORAGE_BACKENDS = ("LOCAL", "S3")
_raw_storage_backend = str(get_config("STORAGE_BACKEND", "LOCAL") or "LOCAL").strip().upper()
if _raw_storage_backend not in STORAGE_BACKENDS:
    logger.error(
        f"core.config - Invalid STORAGE_BACKEND {_raw_storage_backend!r}; "
        f"expected one of {STORAGE_BACKENDS}. Falling back to 'LOCAL'."
    )
    _raw_storage_backend = "LOCAL"
STORAGE_BACKEND = _raw_storage_backend

LOCAL_STORAGE_ROOT = Path(
    str(get_config("LOCAL_STORAGE_ROOT", str(BASE_DIR / "data" / "media")) or (BASE_DIR / "data" / "media"))
).resolve()

S3_ENDPOINT_URL = (str(get_config("S3_ENDPOINT_URL", "") or "").strip()) or None
S3_BUCKET = (str(get_config("S3_BUCKET", "") or "").strip()) or None
S3_ACCESS_KEY_ID = (str(get_config("S3_ACCESS_KEY_ID", "") or "").strip()) or None
S3_SECRET_ACCESS_KEY = (str(get_config("S3_SECRET_ACCESS_KEY", "") or "").strip()) or None
S3_REGION = str(get_config("S3_REGION", "auto") or "auto").strip()
S3_PREFIX = str(get_config("S3_PREFIX", "educator-eval") or "").strip().strip("/")
S3_PRESIGNED_TTL_SECONDS = _get_int("S3_PRESIGNED_TTL_SECONDS", 900)

FFPROBE_BIN = str(get_config("FFPROBE_BIN", "ffprobe") or "ffprobe").strip()
FFPROBE_TIMEOUT_SECONDS = _get_int("FFPROBE_TIMEOUT_SECONDS", 20)
MEDIA_REQUIRE_FFPROBE = _get_bool("MEDIA_REQUIRE_FFPROBE", False)

VIDEO_MIN_DURATION_SECONDS = _get_float("VIDEO_MIN_DURATION_SECONDS", 5.0)
VIDEO_MAX_DURATION_SECONDS = _get_float("VIDEO_MAX_DURATION_SECONDS", 240.0)
VIDEO_MAX_SIZE_MB = _get_int("VIDEO_MAX_SIZE_MB", 200)

# ── Content Types ────────────────────────────────────────────
INVALID_CONTENT_TYPES = {
    "PROMOTIONAL_OR_SCRIPTED",
    "SILENT_OR_INAUDIBLE",
    "OTHER_UNRELATED",
}

# ── Conduct moderation ──────────────────────────────────────
MODERATION_SEVERITIES = ("NONE", "LOW", "MEDIUM", "HIGH", "CRITICAL")
CONDUCT_REDO_LIMIT = 1               # MEDIUM incidents allowed before the session is held

# ── Admin Auth & Sessions (Phase 0.3) ───────────────────────
ADMIN_ROLES = ("REVIEWER", "SENIOR_REVIEWER", "CONTENT_EDITOR", "SUPERADMIN")
ADMIN_STATUSES = ("ACTIVE", "DISABLED")
ADMIN_SESSION_TTL_HOURS = int(get_config("ADMIN_SESSION_TTL_HOURS", "12"))

# ── Educator Auth / LMS SSO Handoff (Phase 0.4) ─────────────
# Shared HS256 secret with the OLL LMS. Never hardcoded: SSO fails closed when unset.
EDUCATOR_AUTH_MODES = ("LMS_SSO", "LOCAL_DEV")
EDUCATOR_STATUSES = ("INVITED", "ACTIVE", "SUSPENDED", "ARCHIVED")
LMS_SSO_SECRET = (str(get_config("LMS_SSO_SECRET", "") or "").strip()) or None
_raw_auth_mode = str(get_config("EDUCATOR_AUTH_MODE", "") or "").strip().upper()
if _raw_auth_mode not in EDUCATOR_AUTH_MODES:
    if _raw_auth_mode:
        logger.error(
            f"core.config - Invalid EDUCATOR_AUTH_MODE {_raw_auth_mode!r}; "
            f"expected one of {EDUCATOR_AUTH_MODES}. Falling back to auto-detection."
        )
    _raw_auth_mode = "LMS_SSO" if LMS_SSO_SECRET else "LOCAL_DEV"
EDUCATOR_AUTH_MODE = _raw_auth_mode
LMS_PORTAL_URL = str(get_config("LMS_PORTAL_URL", "https://lms.oll.co/teacher"))
LMS_SSO_MAX_TTL_SECONDS = int(get_config("LMS_SSO_MAX_TTL_SECONDS", "300"))
LMS_SSO_CLOCK_SKEW_SECONDS = int(get_config("LMS_SSO_CLOCK_SKEW_SECONDS", "30"))
EDUCATOR_SESSION_TTL_HOURS = float(get_config("EDUCATOR_SESSION_TTL_HOURS", "8"))

# ── Review Workflow ──────────────────────────────────────────
SECURITY_FLAG_REASON = "CRITICAL_SECURITY_FLAG"
CONDUCT_FLAG_REASON = "CONDUCT_FLAG"
SYSTEM_FLAG_REASONS = (SECURITY_FLAG_REASON, CONDUCT_FLAG_REASON)

# Finished attempts (count towards the weekly limit)
COMPLETED_PHASES = ("CERTIFIED", "ESCALATED", "ESCALATED_CONDUCT", "NOT_CERTIFIED", "REJECTED")

# Phases that need an admin before the educator can move on
ADMIN_PENDING_PHASES = ("ESCALATED", "ESCALATED_PLAGIARISM", "ESCALATED_CONDUCT", "ERROR")

# Ticket service-level targets (hours until a ticket is considered overdue)
TICKET_SLA_HOURS = {
    "conduct": 4,
    "hold": 24,
    "error": 4,
    "report": 48,
    "review": 72,
    "conduct_review": 48,
}

# ── Video Integrity ──────────────────────────────────────────
INTEGRITY_DIR = BASE_DIR / "data" / "integrity"   # models, thumbnails, held videos
FRAME_SAMPLE_SECONDS = 2        # one fingerprint frame every N seconds
FRAME_HASH_DISTANCE = 10        # max differing bits (of 64) for two frames to count as the same
DUPLICATE_FRAME_RATIO = 0.6     # share of aligned frames that must match to call it a copy
FACE_MATCH_THRESHOLD = 0.363    # SFace cosine: below this vs own earlier videos = different person
FACE_SHARED_THRESHOLD = 0.5     # SFace cosine: above this vs another educator = same person