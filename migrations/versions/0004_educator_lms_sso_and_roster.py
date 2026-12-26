"""Add cohorts, educator roster/LMS identity columns, and SSO single-use token ledger.

Revision ID: 0004_educator_lms_sso_and_roster
Revises: 0003_admin_accounts_and_audit
Create Date: 2026-12-26 11:10:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0004_educator_lms_sso_and_roster"
down_revision: Union[str, Sequence[str], None] = "0003_admin_accounts_and_audit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Training cohorts
    op.create_table(
        "cohorts",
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

    # 2. Educator roster / LMS identity columns (existing rows keep all legacy values)
    op.add_column("educators", sa.Column("external_lms_id", sa.Text(), nullable=True))
    op.add_column("educators", sa.Column("email", sa.Text(), nullable=True))
    op.add_column("educators", sa.Column("phone", sa.Text(), nullable=True))
    op.add_column(
        "educators",
        sa.Column(
            "status",
            sa.Text(),
            nullable=False,
            server_default=sa.text("'ACTIVE'::text"),
        ),
    )
    op.add_column(
        "educators",
        sa.Column(
            "first_time_educator",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "educators",
        sa.Column(
            "onboarding_classes_completed",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.add_column(
        "educators",
        sa.Column("cohort_id", postgresql.UUID(as_uuid=False), nullable=True),
    )

    # Legacy rows that were already suspended stay blocked under the new status model
    op.execute("UPDATE educators SET status = 'SUSPENDED' WHERE suspended_at IS NOT NULL")

    op.create_check_constraint(
        "ck_educators_status",
        "educators",
        "status IN ('INVITED', 'ACTIVE', 'SUSPENDED', 'ARCHIVED')",
    )
    op.create_check_constraint(
        "ck_educators_onboarding_classes_nonneg",
        "educators",
        "onboarding_classes_completed >= 0",
    )
    op.create_foreign_key(
        "educators_cohort_id_fkey",
        "educators",
        "cohorts",
        ["cohort_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "uq_educators_external_lms_id",
        "educators",
        ["external_lms_id"],
        unique=True,
        postgresql_where=sa.text("external_lms_id IS NOT NULL"),
    )
    op.create_index(
        "uq_educators_email_lower",
        "educators",
        [sa.text("lower(email)")],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )
    op.create_index("ix_educators_cohort_id", "educators", ["cohort_id"], unique=False)

    # 3. Single-use LMS SSO JWT ledger (replay protection)
    op.create_table(
        "sso_consumed_tokens",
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
    )
    op.create_index(
        "ix_sso_consumed_tokens_expires_at",
        "sso_consumed_tokens",
        ["expires_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_sso_consumed_tokens_expires_at", table_name="sso_consumed_tokens")
    op.drop_table("sso_consumed_tokens")

    op.drop_index("ix_educators_cohort_id", table_name="educators")
    op.drop_index("uq_educators_email_lower", table_name="educators")
    op.drop_index("uq_educators_external_lms_id", table_name="educators")
    op.drop_constraint("educators_cohort_id_fkey", "educators", type_="foreignkey")
    op.drop_constraint("ck_educators_onboarding_classes_nonneg", "educators", type_="check")
    op.drop_constraint("ck_educators_status", "educators", type_="check")

    op.drop_column("educators", "cohort_id")
    op.drop_column("educators", "onboarding_classes_completed")
    op.drop_column("educators", "first_time_educator")
    op.drop_column("educators", "status")
    op.drop_column("educators", "phone")
    op.drop_column("educators", "email")
    op.drop_column("educators", "external_lms_id")

    op.drop_table("cohorts")
