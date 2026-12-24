"""Add admins, auth_sessions, and append-only structured admin_audit_log.

Revision ID: 0003_admin_accounts_and_audit
Revises: 0002_add_processing_jobs
Create Date: 2026-12-24 11:32:00
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0003_admin_accounts_and_audit"
down_revision: Union[str, Sequence[str], None] = "0002_add_processing_jobs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Named administrator accounts
    op.create_table(
        "admins",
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

    # 2. Authenticated login sessions
    op.create_table(
        "auth_sessions",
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
    )
    op.create_index(
        "ix_auth_sessions_subject",
        "auth_sessions",
        ["subject_type", "subject_id"],
        unique=False,
    )

    # 3. Upgrade empty admin_audit_log to structured append-only schema
    op.drop_column("admin_audit_log", "admin_name")
    op.drop_column("admin_audit_log", "session_id")
    op.drop_column("admin_audit_log", "note")
    op.drop_column("admin_audit_log", "internal_note")
    op.drop_column("admin_audit_log", "meta")

    op.add_column(
        "admin_audit_log",
        sa.Column("admin_id", postgresql.UUID(as_uuid=False), nullable=True),
    )
    op.add_column(
        "admin_audit_log",
        sa.Column("admin_email", sa.Text(), nullable=True),
    )
    op.add_column(
        "admin_audit_log",
        sa.Column(
            "before_state",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.add_column(
        "admin_audit_log",
        sa.Column(
            "after_state",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=True,
        ),
    )
    op.add_column(
        "admin_audit_log",
        sa.Column("reason", sa.Text(), nullable=True),
    )
    op.add_column(
        "admin_audit_log",
        sa.Column("ip", sa.Text(), nullable=True),
    )

    op.execute(
        "UPDATE admin_audit_log SET created_at = CURRENT_TIMESTAMP WHERE created_at IS NULL"
    )
    op.alter_column(
        "admin_audit_log",
        "created_at",
        existing_type=sa.DateTime(timezone=False),
        type_=sa.DateTime(timezone=True),
        nullable=False,
        existing_server_default=sa.text("CURRENT_TIMESTAMP"),
        postgresql_using="created_at AT TIME ZONE 'UTC'",
    )

    op.create_foreign_key(
        "admin_audit_log_admin_id_fkey",
        "admin_audit_log",
        "admins",
        ["admin_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index(
        "ix_admin_audit_log_created_at",
        "admin_audit_log",
        ["created_at"],
        unique=False,
    )
    op.create_index(
        "ix_admin_audit_log_action",
        "admin_audit_log",
        ["action"],
        unique=False,
    )
    op.create_index(
        "ix_admin_audit_log_admin_id",
        "admin_audit_log",
        ["admin_id"],
        unique=False,
    )

    # Database-level append-only guard blocking UPDATE and unauthorized DELETE
    op.execute(
        """
        CREATE OR REPLACE FUNCTION enforce_admin_audit_log_append_only()
        RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'UPDATE' THEN
                RAISE EXCEPTION 'admin_audit_log is append-only: UPDATE is prohibited';
            END IF;
            IF TG_OP = 'DELETE'
               AND COALESCE(current_setting('app.audit_test_cleanup', true), '') <> 'allow' THEN
                RAISE EXCEPTION 'admin_audit_log is append-only: DELETE is prohibited';
            END IF;
            RETURN OLD;
        END;
        $$ LANGUAGE plpgsql;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_admin_audit_log_append_only
        BEFORE UPDATE OR DELETE ON admin_audit_log
        FOR EACH ROW
        EXECUTE FUNCTION enforce_admin_audit_log_append_only();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS trg_admin_audit_log_append_only ON admin_audit_log"
    )
    op.execute("DROP FUNCTION IF EXISTS enforce_admin_audit_log_append_only()")

    op.drop_index("ix_admin_audit_log_admin_id", table_name="admin_audit_log")
    op.drop_index("ix_admin_audit_log_action", table_name="admin_audit_log")
    op.drop_index("ix_admin_audit_log_created_at", table_name="admin_audit_log")
    op.drop_constraint(
        "admin_audit_log_admin_id_fkey",
        "admin_audit_log",
        type_="foreignkey",
    )

    op.alter_column(
        "admin_audit_log",
        "created_at",
        existing_type=sa.DateTime(timezone=True),
        type_=sa.DateTime(timezone=False),
        nullable=True,
        existing_server_default=sa.text("CURRENT_TIMESTAMP"),
        postgresql_using="created_at AT TIME ZONE 'UTC'",
    )

    op.drop_column("admin_audit_log", "ip")
    op.drop_column("admin_audit_log", "reason")
    op.drop_column("admin_audit_log", "after_state")
    op.drop_column("admin_audit_log", "before_state")
    op.drop_column("admin_audit_log", "admin_email")
    op.drop_column("admin_audit_log", "admin_id")

    op.add_column("admin_audit_log", sa.Column("admin_name", sa.Text(), nullable=True))
    op.add_column("admin_audit_log", sa.Column("session_id", sa.Text(), nullable=True))
    op.add_column("admin_audit_log", sa.Column("note", sa.Text(), nullable=True))
    op.add_column(
        "admin_audit_log", sa.Column("internal_note", sa.Text(), nullable=True)
    )
    op.add_column(
        "admin_audit_log",
        sa.Column("meta", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )

    op.drop_index("ix_auth_sessions_subject", table_name="auth_sessions")
    op.drop_table("auth_sessions")
    op.drop_table("admins")
