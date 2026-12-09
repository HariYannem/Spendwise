"""Add per-user idempotency keys to transaction creation.

Revision ID: 0002_transaction_idempotency
Revises: 0001_initial
Create Date: 2026-12-01
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_transaction_idempotency"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("transactions", sa.Column("idempotency_key", sa.Uuid(), nullable=True))
    op.create_unique_constraint(
        "uq_transactions_user_idempotency_key",
        "transactions",
        ["user_id", "idempotency_key"],
    )


def downgrade() -> None:
    op.drop_constraint("uq_transactions_user_idempotency_key", "transactions", type_="unique")
    op.drop_column("transactions", "idempotency_key")
