"""SW-28: personal money advice from the user's own data - SpendWise's own rules, no outside AI.

Works out where the user could cut back and how much they could save next month:
- categories running above the user's usual (average of recent months),
- the biggest *flexible* categories (food & dining, shopping, entertainment, ...),
- frequent small purchases (e.g. many food orders),
- subscriptions and repeating payments,
- budgets that are over.
Each tip carries the figures it's based on and a suggested saving.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

from sqlalchemy import extract, func, select
from sqlalchemy.orm import Session

from app.models.category import Category
from app.models.enums import TransactionType
from app.models.transaction import Transaction
from app.services.budget_service import list_budgets_with_status
from app.services.forecast_service import build_forecast
from app.models.user import User
from app.utils.dates import add_months, first_day_of_month, month_range
from app.utils.money import ZERO, money

ESSENTIAL = {"Housing", "Utilities", "Healthcare", "Education"}
FLEXIBLE = {"Food & Dining", "Shopping", "Entertainment", "Subscriptions", "Personal Care", "Travel", "Other Expense"}
HISTORY_MONTHS = 3
ABOVE_USUAL_RATIO = Decimal("1.2")
FLEXIBLE_CUT = Decimal("0.15")  # suggest trimming flexible categories by 15%
MIN_SAVING = Decimal("100")


def round_down(amount: Decimal, step: int = 50) -> Decimal:
    if amount <= 0:
        return ZERO
    return money((amount / step).to_integral_value(rounding=ROUND_FLOOR) * step)


def round_up(amount: Decimal, step: int = 50) -> Decimal:
    if amount <= 0:
        return ZERO
    return money((amount / step).to_integral_value(rounding=ROUND_CEILING) * step)


@dataclass
class Tip:
    category: str
    text: str
    saving: Decimal
    priority: int


@dataclass
class CategoryPicture:
    name: str
    this_month: Decimal  # projected for the current month when a forecast exists, else actual
    so_far: Decimal
    usual: Decimal | None  # average of recent months; None without history
    count: int
    essential: bool


@dataclass
class Advice:
    month_label: str
    has_history: bool
    categories: list[CategoryPicture]
    tips: list[Tip] = field(default_factory=list)

    @property
    def total_saving(self) -> Decimal:
        return money(sum((t.saving for t in self.tips), ZERO))


def _spend_by_category(db: Session, user_id: uuid.UUID, start: date, end: date) -> dict[str, tuple[Decimal, int]]:
    rows = db.execute(
        select(Category.name, func.sum(Transaction.amount), func.count(Transaction.id))
        .join(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.user_id == user_id,
            Transaction.transaction_type == TransactionType.EXPENSE.value,
            Transaction.transaction_date >= start,
            Transaction.transaction_date < end,
        )
        .group_by(Category.name)
    ).all()
    return {name: (money(total), n) for name, total, n in rows}


def _history_months(db: Session, user_id: uuid.UUID, before: date) -> list[date]:
    y, m = extract("year", Transaction.transaction_date), extract("month", Transaction.transaction_date)
    months = {
        date(int(a), int(b), 1)
        for a, b in db.execute(
            select(y, m)
            .where(
                Transaction.user_id == user_id,
                Transaction.transaction_date >= add_months(before, -HISTORY_MONTHS),
                Transaction.transaction_date < before,
            )
            .distinct()
        ).all()
    }
    return sorted(months)


def frequent_merchants(db: Session, user_id: uuid.UUID, start: date, end: date) -> list[tuple[str, str, int, Decimal]]:
    """(description, category, count, total) for repeated flexible purchases in the period."""
    rows = db.execute(
        select(func.lower(func.trim(Transaction.description)), Category.name, func.count(Transaction.id), func.sum(Transaction.amount))
        .join(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.user_id == user_id,
            Transaction.transaction_type == TransactionType.EXPENSE.value,
            Transaction.transaction_date >= start,
            Transaction.transaction_date < end,
        )
        .group_by(func.lower(func.trim(Transaction.description)), Category.name)
        .having(func.count(Transaction.id) >= 3)
        .order_by(func.sum(Transaction.amount).desc())
    ).all()
    return [(d.title(), c, n, money(t)) for d, c, n, t in rows if c in FLEXIBLE]


def recurring_payments(db: Session, user_id: uuid.UUID, today: date) -> list[tuple[str, str, Decimal, int]]:
    """(description, category, typical amount, months seen) for payments that repeat across months,
    plus anything in the Subscriptions category, over the last 4 months."""
    start = add_months(first_day_of_month(today), -3)
    y, m = extract("year", Transaction.transaction_date), extract("month", Transaction.transaction_date)
    rows = db.execute(
        select(func.lower(func.trim(Transaction.description)), Category.name, y, m, func.sum(Transaction.amount))
        .join(Category, Transaction.category_id == Category.id)
        .where(
            Transaction.user_id == user_id,
            Transaction.transaction_type == TransactionType.EXPENSE.value,
            Transaction.transaction_date >= start,
            Transaction.transaction_date <= today,
        )
        .group_by(func.lower(func.trim(Transaction.description)), Category.name, y, m)
    ).all()
    seen: dict[tuple[str, str], list[Decimal]] = defaultdict(list)
    for d, c, _, _, total in rows:
        seen[(d, c)].append(money(total))
    result = []
    for (d, c), amounts in seen.items():
        similar = len(amounts) >= 2 and max(amounts) <= min(amounts) * Decimal("1.25")
        if similar or c == "Subscriptions":
            typical = money(sorted(amounts)[len(amounts) // 2])
            result.append((d.title(), c, typical, len(amounts)))
    return sorted(result, key=lambda r: -r[2])


def build_advice(db: Session, user: User, today: date) -> Advice:
    current = first_day_of_month(today)
    start, end = month_range(current)
    actual = _spend_by_category(db, user.id, start, end)

    forecast = build_forecast(db, user, current, today)
    projected = {c.name: c.projected for c in forecast.categories} if forecast.available else {}

    months = _history_months(db, user.id, current)
    usual: dict[str, Decimal] = {}
    if months:
        totals: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for mth in months:
            s, e = month_range(mth)
            for name, (total, _) in _spend_by_category(db, user.id, s, e).items():
                totals[name] += total
        usual = {name: money(total / len(months)) for name, total in totals.items()}

    names = set(actual) | set(usual)
    pictures = []
    for name in names:
        so_far, count = actual.get(name, (ZERO, 0))
        pictures.append(
            CategoryPicture(
                name=name,
                this_month=projected.get(name, so_far),
                so_far=so_far,
                usual=usual.get(name, ZERO) if months else None,
                count=count,
                essential=name in ESSENTIAL,
            )
        )
    pictures.sort(key=lambda p: -p.this_month)
    advice = Advice(month_label=current.strftime("%B"), has_history=bool(months), categories=pictures)

    cur = user.preferred_currency
    fmt = lambda v: f"{cur} {money(v):,.2f}"  # noqa: E731
    best: dict[str, Tip] = {}

    def offer(tip: Tip) -> None:
        if tip.saving < MIN_SAVING:
            return
        if tip.category not in best or tip.saving > best[tip.category].saving:
            best[tip.category] = tip

    # 1. Running above the user's usual.
    for p in pictures:
        if p.usual and p.this_month > p.usual * ABOVE_USUAL_RATIO and not p.essential:
            saving = round_down(p.this_month - p.usual)
            verb = "is heading for" if p.name in projected else "is at"
            offer(Tip(p.name, f"{p.name} {verb} {fmt(p.this_month)} this month, above your usual {fmt(p.usual)}. "
                      f"Keeping it to your usual saves about {fmt(saving)}.", saving, 90))

    # 2. Over budget.
    for b in list_budgets_with_status(db, user.id, current):
        if b.status == "exceeded" and b.category.name not in ESSENTIAL:
            saving = round_down(b.spent - b.amount)
            offer(Tip(b.category.name, f"{b.category.name} is over its budget ({fmt(b.spent)} of {fmt(b.amount)}). "
                      f"Sticking to the budget next month saves {fmt(saving)}.", saving, 85))

    # 3. Frequent purchases.
    for desc, cat, n, total in frequent_merchants(db, user.id, start, end)[:2]:
        avg = total / n
        cut = max(1, n // 4)
        saving = round_down(avg * cut)
        offer(Tip(cat, f"You paid for {desc} {n} times this month ({fmt(total)}). "
                  f"Skipping {cut} of those saves about {fmt(saving)}.", saving, 80))

    # 4. Biggest flexible categories: a modest trim.
    for p in [p for p in pictures if not p.essential and p.name in FLEXIBLE][:3]:
        base = min(p.usual, p.this_month) if p.usual else p.this_month
        saving = round_down(base * FLEXIBLE_CUT)
        offer(Tip(p.name, f"{p.name} is one of your biggest flexible costs (around {fmt(base)} a month). "
                  f"Spending 15% less there saves about {fmt(saving)}.", saving, 60))

    advice.tips = sorted(best.values(), key=lambda t: (-t.priority, -t.saving))[:4]
    return advice


def next_month_plan(advice: Advice) -> list[tuple[str, Decimal]]:
    """Suggested limits for next month for the categories with tips."""
    plan = []
    for tip in advice.tips:
        p = next((c for c in advice.categories if c.name == tip.category), None)
        if p is None:
            continue
        base = min(p.usual, p.this_month) if p.usual else p.this_month
        plan.append((p.name, round_up(base - tip.saving if base > tip.saving else base)))
    return plan


def affordability(db: Session, user: User, today: date, price: Decimal) -> dict:
    """Money left this month after expected spending, and what that means for a purchase."""
    current = first_day_of_month(today)
    start, end = month_range(current)
    rows = dict(
        db.execute(
            select(Transaction.transaction_type, func.sum(Transaction.amount))
            .where(Transaction.user_id == user.id, Transaction.transaction_date >= start, Transaction.transaction_date < end)
            .group_by(Transaction.transaction_type)
        ).all()
    )
    income = money(rows.get("income"))
    spent = money(rows.get("expense"))
    income_source = "this month's income"
    if income == 0:
        months = _history_months(db, user.id, current)
        if months:
            total = db.scalar(
                select(func.sum(Transaction.amount)).where(
                    Transaction.user_id == user.id,
                    Transaction.transaction_type == "income",
                    Transaction.transaction_date >= months[0],
                    Transaction.transaction_date < current,
                )
            )
            income = money((total or 0) / len(months))
            income_source = "your usual monthly income"
    forecast = build_forecast(db, user, current, today)
    expected = forecast.projected_expense if forecast.available else spent
    left = money(income - max(expected, spent))
    return {"income": income, "income_source": income_source, "spent": spent, "expected": max(expected, spent),
            "left": left, "price": money(price), "estimate": forecast.available,
            "days_left": (month_range(current)[1] - timedelta(days=1) - today).days}
