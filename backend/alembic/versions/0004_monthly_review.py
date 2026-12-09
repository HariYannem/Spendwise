"""Monthly review email: a per-user switch (on by default) and a record of reviews already sent.

Revision ID: 0004_monthly_review
Revises: 0003_budget_alert_emails
Create Date: 2026-12-08
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004_monthly_review"
down_revision: str | None = "0003_budget_alert_emails"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("monthly_review", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.create_table(
        "monthly_reviews",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_monthly_reviews"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name="fk_monthly_reviews_user_id_users", ondelete="CASCADE"
        ),
        sa.UniqueConstraint("user_id", "month", name="uq_monthly_reviews_user_id_month"),
    )
    op.create_index("ix_monthly_reviews_user_id", "monthly_reviews", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_monthly_reviews_user_id", table_name="monthly_reviews")
    op.drop_table("monthly_reviews")
    op.drop_column("users", "monthly_review")
