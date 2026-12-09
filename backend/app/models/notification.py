import uuid

from sqlalchemy import ForeignKey, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import TimestampMixin, UUIDPrimaryKeyMixin


class NotificationSent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """An email that was sent (bill reminder, price increase, unusual charge, possible duplicate).

    ``kind`` + ``key`` identify it, e.g. ("bill_reminder", "2026-12-10|netflix"). The unique
    constraint means each one is sent once, even with several API workers.
    """

    __tablename__ = "notifications_sent"
    __table_args__ = (UniqueConstraint("user_id", "kind", "key"),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    kind: Mapped[str] = mapped_column(String(30), nullable=False)
    key: Mapped[str] = mapped_column(String(200), nullable=False)
