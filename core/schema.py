# core/schema.py
"""
SQLAlchemy Core MetaData capturing the PostgreSQL database schema.
Used by Alembic (`migrations/env.py`) for schema drift verification (`alembic check`)
and migration autogeneration.
"""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

metadata = sa.MetaData()

# 1. Identity layer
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
    sa.PrimaryKeyConstraint("id", name="educators_pkey"),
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

# 6. Admin audit trail
admin_audit_log = sa.Table(
    "admin_audit_log",
    metadata,
    sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=False),
        nullable=True,
        server_default=sa.text("CURRENT_TIMESTAMP"),
    ),
    sa.Column("admin_name", sa.Text(), nullable=True),
    sa.Column("action", sa.Text(), nullable=False),
    sa.Column("target_type", sa.Text(), nullable=True),
    sa.Column("target_id", sa.Text(), nullable=True),
    sa.Column("session_id", sa.Text(), nullable=True),
    sa.Column("note", sa.Text(), nullable=True),
    sa.Column("internal_note", sa.Text(), nullable=True),
    sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.PrimaryKeyConstraint("id", name="admin_audit_log_pkey"),
)

# 7. Reviewer ticket soft locks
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
