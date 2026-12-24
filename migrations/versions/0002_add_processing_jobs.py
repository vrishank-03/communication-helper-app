"""Add processing_jobs table for leased background job coordination.

Revision ID: 0002_add_processing_jobs
Revises: 0001_initial_baseline
Create Date: 2026-12-24 11:02:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0002_add_processing_jobs"
down_revision: Union[str, Sequence[str], None] = "0001_initial_baseline"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "processing_jobs",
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
    )
    op.create_index(
        "ix_processing_jobs_session_status",
        "processing_jobs",
        ["session_id", "status"],
        unique=False,
    )
    op.create_index(
        "uq_processing_jobs_active_session_task",
        "processing_jobs",
        ["session_id", "task_type"],
        unique=True,
        postgresql_where=sa.text(
            "status = ANY (ARRAY['QUEUED'::text, 'RUNNING'::text])"
        ),
    )


def downgrade() -> None:
    op.drop_index(
        "uq_processing_jobs_active_session_task",
        table_name="processing_jobs",
    )
    op.drop_index(
        "ix_processing_jobs_session_status",
        table_name="processing_jobs",
    )
    op.drop_table("processing_jobs")
