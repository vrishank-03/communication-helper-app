"""Add media_objects table and submissions.media_object_id linkage.

Revision ID: 0005_media_objects_and_storage
Revises: 0004_educator_lms_sso_and_roster
Create Date: 2026-12-26 14:05:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0005_media_objects_and_storage"
down_revision: Union[str, Sequence[str], None] = "0004_educator_lms_sso_and_roster"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Durable media object catalog (LOCAL filesystem + S3-compatible object storage)
    op.create_table(
        "media_objects",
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
    )
    op.create_index(
        "ix_media_objects_sha256",
        "media_objects",
        ["sha256"],
        unique=False,
    )

    # 2. Link submissions -> media_objects cleanly while preserving legacy rows
    op.add_column(
        "submissions",
        sa.Column("media_object_id", postgresql.UUID(as_uuid=False), nullable=True),
    )
    op.create_foreign_key(
        "submissions_media_object_id_fkey",
        "submissions",
        "media_objects",
        ["media_object_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_submissions_media_object_id",
        "submissions",
        ["media_object_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_submissions_media_object_id", table_name="submissions")
    op.drop_constraint(
        "submissions_media_object_id_fkey",
        "submissions",
        type_="foreignkey",
    )
    op.drop_column("submissions", "media_object_id")

    op.drop_index("ix_media_objects_sha256", table_name="media_objects")
    op.drop_table("media_objects")
