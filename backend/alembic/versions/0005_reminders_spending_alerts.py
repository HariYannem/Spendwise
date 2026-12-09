"""Bill reminders and spending alerts: a per-user bill reminder switch (on by default) and a record
of notification emails already sent.

Revision ID: 0005_reminders_spending_alerts
Revises: 0004_monthly_review
Create Date: 2026-12-08
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_reminders_spending_alerts"
down_revision: str | None = "0004_monthly_review"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("bill_reminders", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "notifications_sent",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("key", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_notifications_sent"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_notifications_sent_user_id_users", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("user_id", "kind", "key", name="uq_notifications_sent_user_id_kind_key"),
    )
    op.create_index("ix_notifications_sent_user_id", "notifications_sent", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_notifications_sent_user_id", table_name="notifications_sent")
    op.drop_table("notifications_sent")
    op.drop_column("users", "bill_reminders")
