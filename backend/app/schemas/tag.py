import re
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated

from pydantic import AfterValidator, BaseModel, Field, model_validator

from app.schemas.common import HexColor, Money
from app.schemas.transaction import TagBrief, TransactionRead

TAG_NAME_RE = re.compile(r"^[\w&' -]+$")
MAX_BULK_IDS = 1000


def clean_tag_name(value: str) -> str:
    """'  #Goa   trip ' -> 'Goa trip'. Letters, digits, spaces, - _ & ' only; 1-40 characters."""
    name = " ".join(str(value).replace("#", " ").split())
    if not name:
        raise ValueError("Tag name is required")
    if len(name) > 40:
        raise ValueError("Tag name must be at most 40 characters")
    if not TAG_NAME_RE.match(name):
        raise ValueError("Tag names can use letters, numbers, spaces, - _ & and '")
    return name


TagName = Annotated[str, AfterValidator(clean_tag_name)]


class _TripFields(BaseModel):
    start_date: date | None = None
    end_date: date | None = None
    budget: Money | None = None

    @model_validator(mode="after")
    def _check_trip(self):
        if (self.start_date is None) != (self.end_date is None):
            raise ValueError("A trip needs both a start date and an end date")
        if self.start_date and self.end_date and self.start_date > self.end_date:
            raise ValueError("The trip's end date must be on or after its start date")
        if self.start_date and self.end_date and (self.end_date - self.start_date).days > 366:
            raise ValueError("A trip can last at most a year")
        if self.budget is not None and self.start_date is None:
            raise ValueError("A budget can only be set on a trip (a tag with dates)")
        return self


class TagCreate(_TripFields):
    name: TagName
    color: HexColor = "#0d9488"


class TagUpdate(BaseModel):
    """Partial update. Send start_date, end_date and budget as null to turn a trip back into a plain tag."""

    name: TagName | None = None
    color: HexColor | None = None
    start_date: date | None = None
    end_date: date | None = None
    budget: Money | None = None


class TagRead(TagBrief):
    start_date: date | None
    end_date: date | None
    budget: Decimal | None
    is_trip: bool
    created_at: datetime
    # Usage, across all the tag's transactions.
    transaction_count: int = 0
    total_spent: Decimal = Decimal("0.00")
    first_date: date | None = None
    last_date: date | None = None


class TagCategoryTotal(BaseModel):
    name: str
    color: str
    amount: Decimal
    percent: Decimal
    count: int


class TagSummary(BaseModel):
    tag: TagRead
    total_spent: Decimal
    total_income: Decimal
    expense_count: int
    days: int  # trip length, or days between the first and last tagged transaction
    per_day: Decimal
    budget_remaining: Decimal | None
    budget_percent: Decimal | None
    by_category: list[TagCategoryTotal]
    top_expenses: list[TransactionRead]


class TagCandidate(BaseModel):
    transaction: TransactionRead
    suggested: bool  # pre-ticked: trip spending rather than a regular bill (rent, utilities, subscriptions)


class TagCandidates(BaseModel):
    tag: TagRead
    items: list[TagCandidate]
    truncated: bool


class TagTransactionsChange(BaseModel):
    add: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_BULK_IDS)
    remove: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_BULK_IDS)


class TagTransactionsResult(BaseModel):
    added: int
    removed: int
    transaction_count: int
