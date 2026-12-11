"""Tags and trips: usage totals, trip summaries, tagging in bulk and finding tag names in text.

Every query is limited to one user's own tags and transactions.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from app.models.category import Category
from app.models.enums import TransactionType
from app.models.tag import Tag, transaction_tags
from app.models.transaction import Transaction
from app.schemas.tag import TagCandidate, TagCandidates, TagCategoryTotal, TagRead, TagSummary
from app.schemas.transaction import TransactionRead
from app.utils.money import ZERO, money, percent

# Regular bills that happen to fall inside a trip's dates aren't trip spending, so they start unticked.
REGULAR_CATEGORIES = frozenset({"Housing", "Utilities", "Subscriptions", "Education"})
MAX_CANDIDATES = 500
TOP_EXPENSES = 5
_NON_TAG_CHARS = re.compile(r"[^\w&' -]+")


@dataclass
class TagStats:
    count: int = 0
    total_spent: Decimal = ZERO
    total_income: Decimal = ZERO
    expense_count: int = 0
    first_date: date | None = None
    last_date: date | None = None


def tag_key(name: str) -> str:
    """How tags are compared: 'Goa-Trip', 'goa_trip' and 'goa  trip' all become 'goa trip'."""
    return " ".join(re.sub(r"[-_]+", " ", name.lower()).split())


def get_owned_tag(db: Session, user_id: uuid.UUID, tag_id: uuid.UUID) -> Tag | None:
    return db.scalar(select(Tag).where(Tag.id == tag_id, Tag.user_id == user_id))


def find_tag_by_name(db: Session, user_id: uuid.UUID, name: str, exclude_id: uuid.UUID | None = None) -> Tag | None:
    key = tag_key(name)
    for tag in db.scalars(select(Tag).where(Tag.user_id == user_id)).all():
        if tag.id != exclude_id and tag_key(tag.name) == key:
            return tag
    return None


def resolve_tag_ids(db: Session, user_id: uuid.UUID, tag_ids: list[uuid.UUID]) -> list[Tag]:
    """The user's own tags for these ids, or ValueError if any is missing (or someone else's)."""
    wanted = list(dict.fromkeys(tag_ids))
    if not wanted:
        return []
    tags = db.scalars(select(Tag).where(Tag.user_id == user_id, Tag.id.in_(wanted))).all()
    if len(tags) != len(wanted):
        raise ValueError("Tag not found")
    return sorted(tags, key=lambda t: t.name.lower())


def tag_stats(db: Session, user_id: uuid.UUID, tag_ids: list[uuid.UUID] | None = None) -> dict[uuid.UUID, TagStats]:
    stmt = (
        select(
            transaction_tags.c.tag_id,
            Transaction.transaction_type,
            func.count(Transaction.id),
            func.sum(Transaction.amount),
            func.min(Transaction.transaction_date),
            func.max(Transaction.transaction_date),
        )
        .join(Transaction, Transaction.id == transaction_tags.c.transaction_id)
        .where(Transaction.user_id == user_id)
        .group_by(transaction_tags.c.tag_id, Transaction.transaction_type)
    )
    if tag_ids is not None:
        stmt = stmt.where(transaction_tags.c.tag_id.in_(tag_ids))
    stats: dict[uuid.UUID, TagStats] = {}
    for tag_id, ttype, count, total, first, last in db.execute(stmt).all():
        s = stats.setdefault(tag_id, TagStats())
        s.count += count
        if ttype == TransactionType.EXPENSE.value:
            s.total_spent, s.expense_count = money(total), count
        else:
            s.total_income = money(total)
        s.first_date = min(filter(None, [s.first_date, first]), default=None)
        s.last_date = max(filter(None, [s.last_date, last]), default=None)
    return stats


def to_read(tag: Tag, stats: TagStats | None) -> TagRead:
    s = stats or TagStats()
    return TagRead(
        id=tag.id, name=tag.name, color=tag.color, start_date=tag.start_date, end_date=tag.end_date,
        budget=money(tag.budget) if tag.budget is not None else None, is_trip=tag.is_trip,
        created_at=tag.created_at, transaction_count=s.count, total_spent=s.total_spent,
        first_date=s.first_date, last_date=s.last_date,
    )


def list_tags(db: Session, user_id: uuid.UUID) -> list[TagRead]:
    tags = db.scalars(select(Tag).where(Tag.user_id == user_id)).all()
    stats = tag_stats(db, user_id)
    # Trips first (most recent first), then plain tags by name.
    tags = sorted(tags, key=lambda t: (not t.is_trip, -(t.start_date.toordinal() if t.start_date else 0), t.name.lower()))
    return [to_read(t, stats.get(t.id)) for t in tags]


def _tagged(tag: Tag):
    return Transaction.id.in_(select(transaction_tags.c.transaction_id).where(transaction_tags.c.tag_id == tag.id))


def build_summary(db: Session, user_id: uuid.UUID, tag: Tag) -> TagSummary:
    stats = tag_stats(db, user_id, [tag.id]).get(tag.id, TagStats())
    base = [Transaction.user_id == user_id, _tagged(tag)]
    expense = [*base, Transaction.transaction_type == TransactionType.EXPENSE.value]

    rows = db.execute(
        select(Category.name, Category.color, func.sum(Transaction.amount), func.count(Transaction.id))
        .join(Category, Category.id == Transaction.category_id)
        .where(*expense)
        .group_by(Category.name, Category.color)
        .order_by(func.sum(Transaction.amount).desc())
    ).all()
    by_category = [
        TagCategoryTotal(name=n, color=c, amount=money(t), percent=percent(money(t), stats.total_spent), count=k)
        for n, c, t, k in rows
    ]
    top = db.scalars(
        select(Transaction).where(*expense).order_by(Transaction.amount.desc(), Transaction.transaction_date).limit(TOP_EXPENSES)
    ).all()

    if tag.is_trip:
        days = (tag.end_date - tag.start_date).days + 1
    elif stats.first_date and stats.last_date:
        days = (stats.last_date - stats.first_date).days + 1
    else:
        days = 0
    budget = money(tag.budget) if tag.budget is not None else None
    return TagSummary(
        tag=to_read(tag, stats),
        total_spent=stats.total_spent,
        total_income=stats.total_income,
        expense_count=stats.expense_count,
        days=days,
        per_day=money(stats.total_spent / days) if days else ZERO,
        budget_remaining=money(budget - stats.total_spent) if budget is not None else None,
        budget_percent=percent(stats.total_spent, budget) if budget is not None else None,
        by_category=by_category,
        top_expenses=[TransactionRead.model_validate(t) for t in top],
    )


def trip_candidates(db: Session, user_id: uuid.UUID, tag: Tag) -> TagCandidates:
    """Expenses inside the trip's dates that don't have this tag yet, oldest first."""
    if not tag.is_trip:
        raise ValueError("Only trips (tags with dates) can suggest transactions")
    rows = db.scalars(
        select(Transaction)
        .where(
            Transaction.user_id == user_id,
            Transaction.transaction_type == TransactionType.EXPENSE.value,
            Transaction.transaction_date >= tag.start_date,
            Transaction.transaction_date <= tag.end_date,
            ~_tagged(tag),
        )
        .order_by(Transaction.transaction_date, Transaction.created_at)
        .limit(MAX_CANDIDATES + 1)
    ).all()
    items = [
        TagCandidate(transaction=TransactionRead.model_validate(t), suggested=t.category.name not in REGULAR_CATEGORIES)
        for t in rows[:MAX_CANDIDATES]
    ]
    stats = tag_stats(db, user_id, [tag.id]).get(tag.id)
    return TagCandidates(tag=to_read(tag, stats), items=items, truncated=len(rows) > MAX_CANDIDATES)


def change_tag_transactions(
    db: Session, user_id: uuid.UUID, tag: Tag, add: list[uuid.UUID], remove: list[uuid.UUID]
) -> tuple[int, int]:
    """Tag and untag the user's own transactions. Ids of other users' transactions are ignored."""
    added = removed = 0
    if add:
        owned = set(db.scalars(select(Transaction.id).where(Transaction.user_id == user_id, Transaction.id.in_(set(add)))).all())
        already = set(db.scalars(
            select(transaction_tags.c.transaction_id).where(
                transaction_tags.c.tag_id == tag.id, transaction_tags.c.transaction_id.in_(owned))
        ).all()) if owned else set()
        new = owned - already
        if new:
            db.execute(insert(transaction_tags), [{"transaction_id": t, "tag_id": tag.id} for t in new])
        added = len(new)
    if remove:
        result = db.execute(
            delete(transaction_tags).where(
                transaction_tags.c.tag_id == tag.id, transaction_tags.c.transaction_id.in_(set(remove)))
        )
        removed = result.rowcount or 0
    db.commit()
    return added, removed


def find_tags_in_text(db: Session, user_id: uuid.UUID, text: str) -> list[Tag]:
    """Tags whose name appears in the text as whole words ("my Goa trip" -> tag 'goa-trip'), longest first,
    in the order they appear. A tag named after a whole phrase wins over one of its words."""
    q = " " + tag_key(_NON_TAG_CHARS.sub(" ", text)) + " "
    tags = db.scalars(select(Tag).where(Tag.user_id == user_id)).all()
    found: list[tuple[int, Tag]] = []
    taken: list[tuple[int, int]] = []
    for tag in sorted(tags, key=lambda t: -len(tag_key(t.name))):
        key = tag_key(tag.name)
        if len(key) < 2:
            continue
        start = q.find(f" {key} ")
        if start < 0:
            continue
        span = (start, start + len(key) + 1)
        if any(a < span[1] and span[0] < b for a, b in taken):
            continue
        taken.append(span)
        found.append((start, tag))
    return [t for _, t in sorted(found, key=lambda x: x[0])]
