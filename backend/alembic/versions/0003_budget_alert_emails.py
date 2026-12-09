"""Budget alert emails: a per-user switch (on by default) and a record of alerts already sent.

Revision ID: 0003_budget_alert_emails
Revises: 0002_transaction_idempotency
Create Date: 2026-12-07
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_budget_alert_emails"
down_revision: str | None = "0002_transaction_idempotency"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("email_alerts", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "budget_alerts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("budget_id", sa.Uuid(), nullable=False),
        sa.Column("level", sa.String(10), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_budget_alerts"),
        sa.ForeignKeyConstraint(
            ["budget_id"], ["budgets.id"], name="fk_budget_alerts_budget_id_budgets", ondelete="CASCADE"
        ),
        sa.CheckConstraint("level IN ('warning', 'exceeded')", name="ck_budget_alerts_level_valid"),
        sa.UniqueConstraint("budget_id", "level", name="uq_budget_alerts_budget_id_level"),
    )
    op.create_index("ix_budget_alerts_budget_id", "budget_alerts", ["budget_id"])


def downgrade() -> None:
    op.drop_index("ix_budget_alerts_budget_id", table_name="budget_alerts")
    op.drop_table("budget_alerts")
    op.drop_column("users", "email_alerts")
