# core/schema.py
"""
SQLAlchemy Core MetaData capturing the PostgreSQL database schema.
Used by Alembic (`migrations/env.py`) for schema drift verification (`alembic check`)
and migration autogeneration.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

# 0. Training cohorts (Phase 0.4)
cohorts = sa.Table(
    "cohorts",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("training_completed_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.PrimaryKeyConstraint("id", name="cohorts_pkey"),
    sa.UniqueConstraint("name", name="cohorts_name_key"),
)

# 1. Identity layer (roster + LMS SSO identity, Phase 0.4)
educators = sa.Table(
    "educators",
    metadata,
    sa.Column("id", sa.Text(), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column("suspended_at", sa.DateTime(timezone=False), nullable=True),
    sa.Column("suspension_reason", sa.Text(), nullable=True),
    sa.Column("external_lms_id", sa.Text(), nullable=True),
    sa.Column("email", sa.Text(), nullable=True),
    sa.Column("phone", sa.Text(), nullable=True),
    sa.Column(
        "status",
        sa.Text(),
        nullable=False,
        server_default=sa.text("'ACTIVE'::text"),
    ),
    sa.Column(
        "first_time_educator",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column(
        "onboarding_classes_completed",
        sa.Integer(),
        nullable=False,
        server_default=sa.text("0"),
    ),
    sa.Column("cohort_id", postgresql.UUID(as_uuid=False), nullable=True),
    sa.PrimaryKeyConstraint("id", name="educators_pkey"),
    sa.CheckConstraint(
        "status IN ('INVITED', 'ACTIVE', 'SUSPENDED', 'ARCHIVED')",
        name="ck_educators_status",
    ),
    sa.CheckConstraint(
        "onboarding_classes_completed >= 0",
        name="ck_educators_onboarding_classes_nonneg",
    ),
    sa.ForeignKeyConstraint(
        ["cohort_id"],
        ["cohorts.id"],
        name="educators_cohort_id_fkey",
        ondelete="SET NULL",
    ),
    sa.Index(
        "uq_educators_external_lms_id",
        "external_lms_id",
        unique=True,
        postgresql_where=sa.text("external_lms_id IS NOT NULL"),
    ),
    sa.Index(
        "uq_educators_email_lower",
        sa.text("lower(email)"),
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    ),
    sa.Index("ix_educators_cohort_id", "cohort_id"),
)

# 1b. Single-use LMS SSO JWT ledger for replay protection (Phase 0.4)
sso_consumed_tokens = sa.Table(
    "sso_consumed_tokens",
    metadata,
    sa.Column("jti", sa.Text(), nullable=False),
    sa.Column("subject_id", sa.Text(), nullable=False),
    sa.Column(
        "consumed_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint("jti", name="sso_consumed_tokens_pkey"),
    sa.Index("ix_sso_consumed_tokens_expires_at", "expires_at"),
)

# 2. Evaluation state-machine
evaluation_sessions = sa.Table(
    "evaluation_sessions",
    metadata,
    sa.Column("id", sa.Text(), nullable=False),
    sa.Column("educator_id", sa.Text(), nullable=True),
    sa.Column("scenario", sa.Text(), nullable=False),
    sa.Column("nonce", sa.Text(), nullable=True),
    sa.Column(
        "phase",
        sa.Text(),
        nullable=False,
        server_default=sa.text("'AWAITING_VIDEO'::text"),
    ),
    sa.Column(
        "round_number",
        sa.Integer(),
        nullable=False,
        server_default=sa.text("1"),
    ),
    sa.Column(
        "conversation",
        postgresql.JSONB(astext_type=sa.Text()),
        nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    ),
    sa.Column(
        "state_data",
        postgresql.JSONB(astext_type=sa.Text()),
        nullable=False,
        server_default=sa.text("'{}'::jsonb"),
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column(
        "excluded_from_limit",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.PrimaryKeyConstraint("id", name="evaluation_sessions_pkey"),
    sa.ForeignKeyConstraint(
        ["educator_id"],
        ["educators.id"],
        name="evaluation_sessions_educator_id_fkey",
    ),
)

# 2b. Pluggable media storage catalog (Phase 0.5)
media_objects = sa.Table(
    "media_objects",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
    sa.Column("storage_backend", sa.Text(), nullable=False),
    sa.Column("bucket", sa.Text(), nullable=True),
    sa.Column("object_key", sa.Text(), nullable=False),
    sa.Column("content_type", sa.Text(), nullable=False),
    sa.Column("size_bytes", sa.BigInteger(), nullable=False),
    sa.Column("sha256", sa.Text(), nullable=False),
    sa.Column("duration_seconds", sa.Double(), nullable=True),
    sa.Column(
        "has_video",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("true"),
    ),
    sa.Column(
        "has_audio",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("true"),
    ),
    sa.Column("video_codec", sa.Text(), nullable=True),
    sa.Column("audio_codec", sa.Text(), nullable=True),
    sa.Column("width", sa.Integer(), nullable=True),
    sa.Column("height", sa.Integer(), nullable=True),
    sa.Column(
        "probe_metadata",
        postgresql.JSONB(astext_type=sa.Text()),
        nullable=True,
    ),
    sa.Column(
        "status",
        sa.Text(),
        nullable=False,
        server_default=sa.text("'ACTIVE'::text"),
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint("id", name="media_objects_pkey"),
    sa.UniqueConstraint("object_key", name="media_objects_object_key_key"),
    sa.CheckConstraint(
        "storage_backend IN ('LOCAL', 'S3')",
        name="ck_media_objects_storage_backend",
    ),
    sa.CheckConstraint(
        "size_bytes > 0",
        name="ck_media_objects_size_bytes_pos",
    ),
    sa.CheckConstraint(
        "duration_seconds IS NULL OR duration_seconds >= 0",
        name="ck_media_objects_duration_nonneg",
    ),
    sa.CheckConstraint(
        "status IN ('ACTIVE', 'DELETED', 'MISSING')",
        name="ck_media_objects_status",
    ),
    sa.Index("ix_media_objects_sha256", "sha256"),
)

# 3. Anti-replay / integrity layer
submissions = sa.Table(
    "submissions",
    metadata,
    sa.Column("id", sa.Text(), nullable=False),
    sa.Column("session_id", sa.Text(), nullable=True),
    sa.Column("educator_id", sa.Text(), nullable=True),
    sa.Column("file_sha256", sa.Text(), nullable=False),
    sa.Column("task_type", sa.Text(), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column("frame_hashes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column("face_embedding", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column("thumbnail", sa.Text(), nullable=True),
    sa.Column(
        "verified",
        sa.Boolean(),
        nullable=False,
        server_default=sa.text("false"),
    ),
    sa.Column("media_object_id", postgresql.UUID(as_uuid=False), nullable=True),
    sa.PrimaryKeyConstraint("id", name="submissions_pkey"),
    sa.UniqueConstraint("file_sha256", name="submissions_file_sha256_key"),
    sa.ForeignKeyConstraint(
        ["session_id"],
        ["evaluation_sessions.id"],
        name="submissions_session_id_fkey",
    ),
    sa.ForeignKeyConstraint(
        ["educator_id"],
        ["educators.id"],
        name="submissions_educator_id_fkey",
    ),
    sa.ForeignKeyConstraint(
        ["media_object_id"],
        ["media_objects.id"],
        name="submissions_media_object_id_fkey",
        ondelete="SET NULL",
    ),
    sa.Index("ix_submissions_media_object_id", "media_object_id"),
)

# 4. Educator flag / dispute & conduct/security ticket tracking
evaluation_flags = sa.Table(
    "evaluation_flags",
    metadata,
    sa.Column("id", sa.Text(), nullable=False),
    sa.Column("session_id", sa.Text(), nullable=True),
    sa.Column("educator_id", sa.Text(), nullable=True),
    sa.Column("reason", sa.Text(), nullable=False),
    sa.Column("details", sa.Text(), nullable=True),
    sa.Column("screenshot_1", sa.Text(), nullable=True),
    sa.Column("screenshot_2", sa.Text(), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column(
        "status",
        sa.Text(),
        nullable=False,
        server_default=sa.text("'OPEN'::text"),
    ),
    sa.Column("resolution_note", sa.Text(), nullable=True),
    sa.Column("resolved_at", sa.DateTime(timezone=False), nullable=True),
    sa.Column("severity", sa.Text(), nullable=True),
    sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column("resolution_action", sa.Text(), nullable=True),
    sa.Column("resolved_by", sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint("id", name="evaluation_flags_pkey"),
    sa.ForeignKeyConstraint(
        ["session_id"],
        ["evaluation_sessions.id"],
        name="evaluation_flags_session_id_fkey",
    ),
    sa.ForeignKeyConstraint(
        ["educator_id"],
        ["educators.id"],
        name="evaluation_flags_educator_id_fkey",
    ),
)

# 5. Worker attempt telemetry
processing_events = sa.Table(
    "processing_events",
    metadata,
    sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
    sa.Column("session_id", sa.Text(), nullable=True),
    sa.Column("job_id", sa.Text(), nullable=True),
    sa.Column("task_type", sa.Text(), nullable=True),
    sa.Column("attempt", sa.Integer(), nullable=True),
    sa.Column("outcome", sa.Text(), nullable=True),
    sa.Column("error_kind", sa.Text(), nullable=True),
    sa.Column("error_message", sa.Text(), nullable=True),
    sa.Column("transcription_model", sa.Text(), nullable=True),
    sa.Column("grading_model", sa.Text(), nullable=True),
    sa.Column("model_trace", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column("duration_seconds", sa.Double(), nullable=True),
    sa.Column("started_at", sa.DateTime(timezone=False), nullable=True),
    sa.Column(
        "finished_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.PrimaryKeyConstraint("id", name="processing_events_pkey"),
)

# 6. Named administrator accounts (Phase 0.3)
admins = sa.Table(
    "admins",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
    sa.Column("name", sa.Text(), nullable=False),
    sa.Column("email", sa.Text(), nullable=False),
    sa.Column("password_hash", sa.Text(), nullable=False),
    sa.Column(
        "role",
        sa.Text(),
        nullable=False,
        server_default=sa.text("'REVIEWER'::text"),
    ),
    sa.Column(
        "status",
        sa.Text(),
        nullable=False,
        server_default=sa.text("'ACTIVE'::text"),
    ),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
    sa.PrimaryKeyConstraint("id", name="admins_pkey"),
    sa.UniqueConstraint("email", name="admins_email_key"),
    sa.CheckConstraint(
        "role IN ('REVIEWER', 'SENIOR_REVIEWER', 'CONTENT_EDITOR', 'SUPERADMIN')",
        name="ck_admins_role",
    ),
    sa.CheckConstraint(
        "status IN ('ACTIVE', 'DISABLED')",
        name="ck_admins_status",
    ),
)

# 7. Authenticated login sessions for admins & educators (Phase 0.3 / 0.4)
auth_sessions = sa.Table(
    "auth_sessions",
    metadata,
    sa.Column("id", postgresql.UUID(as_uuid=False), nullable=False),
    sa.Column("subject_type", sa.Text(), nullable=False),
    sa.Column("subject_id", sa.Text(), nullable=False),
    sa.Column("token_hash", sa.Text(), nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    sa.Column("ip", sa.Text(), nullable=True),
    sa.Column("user_agent", sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint("id", name="auth_sessions_pkey"),
    sa.UniqueConstraint("token_hash", name="auth_sessions_token_hash_key"),
    sa.CheckConstraint(
        "subject_type IN ('ADMIN', 'EDUCATOR')",
        name="ck_auth_sessions_subject_type",
    ),
    sa.Index("ix_auth_sessions_subject", "subject_type", "subject_id"),
)

# 8. Append-only admin audit trail (Phase 0.3)
admin_audit_log = sa.Table(
    "admin_audit_log",
    metadata,
    sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
    sa.Column("admin_id", postgresql.UUID(as_uuid=False), nullable=True),
    sa.Column("admin_email", sa.Text(), nullable=True),
    sa.Column("action", sa.Text(), nullable=False),
    sa.Column("target_type", sa.Text(), nullable=True),
    sa.Column("target_id", sa.Text(), nullable=True),
    sa.Column(
        "before_state",
        postgresql.JSONB(astext_type=sa.Text()),
        nullable=True,
    ),
    sa.Column(
        "after_state",
        postgresql.JSONB(astext_type=sa.Text()),
        nullable=True,
    ),
    sa.Column("reason", sa.Text(), nullable=True),
    sa.Column("ip", sa.Text(), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.PrimaryKeyConstraint("id", name="admin_audit_log_pkey"),
    sa.ForeignKeyConstraint(
        ["admin_id"],
        ["admins.id"],
        name="admin_audit_log_admin_id_fkey",
        ondelete="RESTRICT",
    ),
    sa.Index("ix_admin_audit_log_created_at", "created_at"),
    sa.Index("ix_admin_audit_log_action", "action"),
    sa.Index("ix_admin_audit_log_admin_id", "admin_id"),
)

# 9. Reviewer ticket soft locks
admin_claims = sa.Table(
    "admin_claims",
    metadata,
    sa.Column("item_key", sa.Text(), nullable=False),
    sa.Column("admin_name", sa.Text(), nullable=False),
    sa.Column(
        "claimed_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.PrimaryKeyConstraint("item_key", name="admin_claims_pkey"),
)

# 8. Leased background video-processing jobs (prevents C4 duplicate/stale worker races)
processing_jobs = sa.Table(
    "processing_jobs",
    metadata,
    sa.Column("id", sa.Text(), nullable=False),
    sa.Column("session_id", sa.Text(), nullable=False),
    sa.Column("task_type", sa.Text(), nullable=False),
    sa.Column(
        "round_number",
        sa.Integer(),
        nullable=False,
        server_default=sa.text("1"),
    ),
    sa.Column(
        "question_index",
        sa.Integer(),
        nullable=False,
        server_default=sa.text("0"),
    ),
    sa.Column(
        "status",
        sa.Text(),
        nullable=False,
        server_default=sa.text("'QUEUED'::text"),
    ),
    sa.Column("idempotency_key", sa.Text(), nullable=False),
    sa.Column("lease_owner", sa.Text(), nullable=True),
    sa.Column("lease_expires_at", sa.DateTime(timezone=False), nullable=True),
    sa.Column(
        "attempt",
        sa.Integer(),
        nullable=False,
        server_default=sa.text("1"),
    ),
    sa.Column("error_kind", sa.Text(), nullable=True),
    sa.Column("error_detail", sa.Text(), nullable=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column("started_at", sa.DateTime(timezone=False), nullable=True),
    sa.Column("finished_at", sa.DateTime(timezone=False), nullable=True),
    sa.Column(
        "updated_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.PrimaryKeyConstraint("id", name="processing_jobs_pkey"),
    sa.UniqueConstraint(
        "idempotency_key",
        name="processing_jobs_idempotency_key_key",
    ),
    sa.ForeignKeyConstraint(
        ["session_id"],
        ["evaluation_sessions.id"],
        name="processing_jobs_session_id_fkey",
    ),
    sa.Index("ix_processing_jobs_session_status", "session_id", "status"),
    sa.Index(
        "uq_processing_jobs_active_session_task",
        "session_id",
        "task_type",
        unique=True,
        postgresql_where=sa.text(
            "status = ANY (ARRAY['QUEUED'::text, 'RUNNING'::text])"
        ),
    ),
)
