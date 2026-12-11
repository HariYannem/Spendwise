"""Tags: free-form labels on transactions ("goa-trip", "wedding") that cut across categories.

A tag with a start and end date is a *trip*: it can also have a budget, and SpendWise can offer
the transactions in those dates for tagging. A transaction can have several tags.
"""

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import CheckConstraint, Column, Date, ForeignKey, Index, Numeric, String, Table, Uuid, text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.models.mixins import MONEY_PRECISION, MONEY_SCALE, TimestampMixin, UUIDPrimaryKeyMixin

transaction_tags = Table(
    "transaction_tags",
    Base.metadata,
    Column("transaction_id", Uuid(as_uuid=True), ForeignKey("transactions.id", ondelete="CASCADE"), primary_key=True),
    Column("tag_id", Uuid(as_uuid=True), ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True),
    Index("ix_transaction_tags_tag_id", "tag_id"),
)


class Tag(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    __tablename__ = "tags"
    __table_args__ = (
        CheckConstraint(
            "(start_date IS NULL AND end_date IS NULL) OR "
            "(start_date IS NOT NULL AND end_date IS NOT NULL AND start_date <= end_date)",
            name="trip_dates",
        ),
        CheckConstraint("budget IS NULL OR budget > 0", name="budget_positive"),
        # Names are unique per user, ignoring case ("Goa trip" and "goa trip" are the same tag).
        Index("uq_tags_user_id_lower_name", "user_id", text("lower(name)"), unique=True),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(40), nullable=False)
    color: Mapped[str] = mapped_column(String(7), nullable=False, default="#0d9488")
    # Trip details (all optional): a tag with dates is a trip.
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    budget: Mapped[Decimal | None] = mapped_column(Numeric(MONEY_PRECISION, MONEY_SCALE, asdecimal=True), nullable=True)

    @property
    def is_trip(self) -> bool:
        return self.start_date is not None and self.end_date is not None
