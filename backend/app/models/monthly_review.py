import uuid
from datetime import date

from sqlalchemy import Date, ForeignKey, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class MonthlyReviewSent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """A monthly review email that was sent. The unique constraint means each user gets each month's
    review once, even with several API workers running the scheduler at the same time."""

    __tablename__ = "monthly_reviews"
    __table_args__ = (UniqueConstraint("user_id", "month"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    month: Mapped[date] = mapped_column(Date, nullable=False)  # first day of the month reviewed
