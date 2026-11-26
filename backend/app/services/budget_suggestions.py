"""SW-24: suggest monthly budgets from the user's own recent spending (no outside AI).

For each expense category: the average monthly spend over the last 3 months
that have any transactions, rounded up to a tidy amount. Months in the window
with no spending in that category count as zero, so one-off purchases don't
inflate the suggestion. Nothing is saved until the user applies suggestions.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date
from decimal import ROUND_CEILING, Decimal

from sqlalchemy import extract, func, select
from sqlalchemy.orm import Session

from app.models.budget import Budget
from app.models.category import Category
from app.models.enums import TransactionType
from app.models.transaction import Transaction
from app.schemas.budget import BudgetSuggestion, BudgetSuggestionMonth, BudgetSuggestions
from app.schemas.category import CategoryRead
from app.utils.dates import add_months, format_month
from app.utils.money import ZERO, money

WINDOW_MONTHS = 3


def round_up_nice(amount: Decimal) -> Decimal:
    """Round up to a tidy budget figure: 50s under 1,000; 100s under 10,000; 500s under 50,000; else 1,000s."""
    if amount <= 0:
        return ZERO
    step = Decimal(50) if amount < 1000 else Decimal(100) if amount < 10000 else Decimal(500) if amount < 50000 else Decimal(1000)
    return money((amount / step).to_integral_value(rounding=ROUND_CEILING) * step)


def suggest_budgets(db: Session, user_id: uuid.UUID, month_start: date) -> BudgetSuggestions:
    window_start = add_months(month_start, -WINDOW_MONTHS)
    year = extract("year", Transaction.transaction_date)
    mon = extract("month", Transaction.transaction_date)

    active = sorted(
        date(int(y), int(m), 1)
        for y, m in db.execute(
            select(year, mon)
            .where(
                Transaction.user_id == user_id,
                Transaction.transaction_date >= window_start,
                Transaction.transaction_date < month_start,
            )
            .distinct()
        ).all()
    )
    result = BudgetSuggestions(month=format_month(month_start), available=False, months_used=[format_month(m) for m in active])
    if not active:
        result.reason = "Budget suggestions need some spending in the last 3 months. Add transactions and check back."
        return result

    totals: dict[uuid.UUID, dict[date, Decimal]] = defaultdict(dict)
    for cid, y, m, total in db.execute(
        select(Transaction.category_id, year, mon, func.sum(Transaction.amount))
        .where(
            Transaction.user_id == user_id,
            Transaction.transaction_type == TransactionType.EXPENSE.value,
            Transaction.transaction_date >= window_start,
            Transaction.transaction_date < month_start,
        )
        .group_by(Transaction.category_id, year, mon)
    ).all():
        totals[cid][date(int(y), int(m), 1)] = money(total)

    categories = {c.id: c for c in db.scalars(select(Category).where(Category.id.in_(list(totals)))).all()}
    existing = dict(
        db.execute(select(Budget.category_id, Budget.amount).where(Budget.user_id == user_id, Budget.month == month_start)).all()
    )
    last_month = add_months(month_start, -1)

    suggestions: list[BudgetSuggestion] = []
    for cid, by_month in totals.items():
        category = categories.get(cid)
        if category is None or category.transaction_type != TransactionType.EXPENSE.value:
            continue
        average = money(sum(by_month.values(), ZERO) / Decimal(len(active)))
        suggested = round_up_nice(average)
        if suggested <= 0:
            continue
        suggestions.append(
            BudgetSuggestion(
                category=CategoryRead.model_validate(category),
                suggested=suggested,
                average=average,
                last_month=by_month.get(last_month, ZERO),
                monthly=[BudgetSuggestionMonth(month=format_month(m), amount=by_month.get(m, ZERO)) for m in active],
                current_budget=money(existing[cid]) if cid in existing else None,
            )
        )
    suggestions.sort(key=lambda s: (-s.suggested, s.category.name.lower()))

    result.available = True
    result.suggestions = suggestions
    result.total_suggested = money(sum((s.suggested for s in suggestions), ZERO))
    if not suggestions:
        result.available = False
        result.reason = "No expenses in the last 3 months to base budgets on."
    return result


def apply_suggestions(db: Session, user_id: uuid.UUID, month_start: date, items: dict[uuid.UUID, Decimal]) -> tuple[int, int]:
    """Create or update budgets for the month. Returns (created, updated). Caller validates categories."""
    existing = {
        b.category_id: b
        for b in db.scalars(select(Budget).where(Budget.user_id == user_id, Budget.month == month_start)).all()
    }
    created = updated = 0
    for category_id, amount in items.items():
        budget = existing.get(category_id)
        if budget is None:
            db.add(Budget(user_id=user_id, category_id=category_id, month=month_start, amount=amount))
            created += 1
        elif budget.amount != amount:
            budget.amount = amount
            updated += 1
    db.commit()
    return created, updated
