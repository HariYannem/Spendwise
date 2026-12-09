import uuid

from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class BudgetAlert(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A budget alert email that was sent, so each level is emailed at most once per budget.

    Removed again when spending drops back below that level (transaction deleted, budget raised),
    so crossing it a second time sends a new email.
    """

    __tablename__ = "budget_alerts"
    __table_args__ = (
        CheckConstraint("level IN ('warning', 'exceeded')", name="level_valid"),
        UniqueConstraint("budget_id", "level"),
    )

    budget_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("budgets.id", ondelete="CASCADE"), nullable=False, index=True
    )
    level: Mapped[str] = mapped_column(String(10), nullable=False)
