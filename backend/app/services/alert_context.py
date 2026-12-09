"""Alert explainer: context that turns an alarm into useful advice.

"Unusually large payment: INR 12,000 at Croma" becomes:

    That's 4x your usual Electronics payment (about INR 3,000).
    You don't have an Electronics budget for December 2026.
    You've spent INR 15,000 on Electronics this month; a usual month is about INR 3,500.
    Your Goa trip goal is INR 8,000 behind schedule.
    Tip: ...                                         <- optional, from the local model

Every figure is computed here from the user's data. The optional tip comes from the agent's model
(free with Ollama), is limited to one sentence, and is dropped if it contains any figure that isn't
in these facts. It's only produced when an alert fires, so it costs almost nothing.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import func, literal_column, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.budget import Budget
from app.models.category import Category
from app.models.enums import TransactionType
from app.models.savings_goal import SavingsGoal
from app.models.transaction import Transaction
from app.models.user import User
from app.utils.dates import add_months, first_day_of_month, month_range
from app.utils.money import ZERO, money

logger = logging.getLogger(__name__)

BEHIND_MIN = Decimal("500")  # only mention goals at least this far behind


@dataclass
class Context:
    lines: list[str] = field(default_factory=list)
    facts: dict = field(default_factory=dict)


def _fmt(user: User, v: Decimal) -> str:
    return f"{user.preferred_currency} {money(v):,.2f}"


def category_context(db: Session, user: User, category_id: uuid.UUID, day: date,
                     include_budget: bool = True) -> Context:
    """Budget status, this month vs a usual month, and goals behind schedule."""
    ctx = Context()
    month = first_day_of_month(day)
    start, end = month_range(month)
    name = db.scalar(select(Category.name).where(Category.id == category_id)) or "this category"
    spent = money(db.scalar(select(func.sum(Transaction.amount)).where(
        Transaction.user_id == user.id, Transaction.category_id == category_id,
        Transaction.transaction_type == TransactionType.EXPENSE.value,
        Transaction.transaction_date >= start, Transaction.transaction_date < end)))
    ctx.facts.update({"category": name, "month": f"{month:%B %Y}", "spent_this_month": str(spent)})

    if include_budget:
        budget = db.scalar(select(Budget.amount).where(
            Budget.user_id == user.id, Budget.category_id == category_id, Budget.month == month))
        if budget is None:
            ctx.lines.append(f"You don't have a {name} budget for {month:%B %Y}.")
            ctx.facts["budget"] = None
        else:
            budget = money(budget)
            ctx.facts["budget"] = str(budget)
            if spent > budget:
                ctx.lines.append(f"Your {name} budget is {_fmt(user, budget)}; you're now over it by {_fmt(user, spent - budget)}.")
                ctx.facts["over_budget_by"] = str(money(spent - budget))
            else:
                ctx.lines.append(f"Your {name} budget is {_fmt(user, budget)}; {_fmt(user, budget - spent)} is left this month.")
                ctx.facts["budget_left"] = str(money(budget - spent))

    usual = _usual_month(db, user.id, category_id, month)
    if usual is not None and usual > 0:
        ctx.lines.append(f"You've spent {_fmt(user, spent)} on {name} this month; a usual month is about {_fmt(user, usual)}.")
        ctx.facts["usual_month"] = str(usual)

    behind = goals_behind(db, user.id, date.today())  # goal progress is always as of today
    for goal_name, amount in behind[:2]:
        ctx.lines.append(f"Your {goal_name} goal is {_fmt(user, amount)} behind schedule.")
    if behind:
        ctx.facts["goals_behind"] = [{"goal": g, "behind_by": str(a)} for g, a in behind[:2]]
    return ctx


def _usual_month(db: Session, user_id: uuid.UUID, category_id: uuid.UUID, month: date) -> Decimal | None:
    """Average monthly spend in a category over the 3 months before ``month`` that had any."""
    since = add_months(month, -3)
    # One expression object for SELECT and GROUP BY ('month' as a literal, not two bound parameters).
    month_of = func.date_trunc(literal_column("'month'"), Transaction.transaction_date)
    rows = db.execute(select(month_of, func.sum(Transaction.amount)).where(
        Transaction.user_id == user_id, Transaction.category_id == category_id,
        Transaction.transaction_type == TransactionType.EXPENSE.value,
        Transaction.transaction_date >= since, Transaction.transaction_date < month,
    ).group_by(month_of)).all()
    if not rows:
        return None
    return money(sum((money(t) for _, t in rows), ZERO) / len(rows))


def goals_behind(db: Session, user_id: uuid.UUID, today: date) -> list[tuple[str, Decimal]]:
    """(goal, amount behind) for goals with a target date whose savings are behind a straight-line
    plan from when the goal was created to its target date. Most behind first."""
    out = []
    for g in db.scalars(select(SavingsGoal).where(SavingsGoal.user_id == user_id, SavingsGoal.target_date.is_not(None))):
        target, saved = money(g.target_amount), money(g.current_amount)
        if saved >= target:
            continue
        start = g.created_at.date() if g.created_at else today
        total_days = (g.target_date - start).days
        if total_days <= 0:
            expected = target
        else:
            elapsed = min(max((today - start).days, 0), total_days)
            expected = money(target * Decimal(elapsed) / Decimal(total_days))
        behind = money(expected - saved)
        if behind >= BEHIND_MIN:
            out.append((g.name, behind))
    return sorted(out, key=lambda x: -x[1])


TIP_PROMPT = """One short, practical, friendly sentence of advice about this payment, for a personal finance alert.
Use only these facts. Mention at most one figure, copied exactly. No greeting, no lists.

Facts: {facts}"""


def ai_tip(facts: dict) -> str | None:
    """One sentence from the agent's model, or None (switched off, model unavailable, or unsafe)."""
    if not settings.alert_ai_summary:
        return None
    from app.services.ai import client as ai_client
    from app.services.ai.agent import ungrounded_figures

    facts_json = json.dumps(facts)
    try:
        provider = ai_client.get_agent_provider()
        convo = provider.chat_start("You give brief, accurate money tips.",
                                    [{"role": "user", "content": TIP_PROMPT.format(facts=facts_json)}])
        step = provider.chat_step(convo, [])
    except Exception as exc:  # model off or slow: the alert goes without a tip
        logger.info("Alert tip skipped: %s", exc)
        return None
    text = " ".join(step.text.split())
    if not text or step.tool_calls or len(text) > 300 or ungrounded_figures(text, [facts_json]):
        return None
    return text
