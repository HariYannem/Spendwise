"""Email the user when a budget reaches its warning level or goes over its limit.

Runs as a background task after a transaction or budget change is saved, so saving stays fast
and a slow or failing email can never block or undo the save. Plain rules, no AI model.

Each level ("warning" at the budget's alert threshold, "exceeded" above 100%) is emailed at most
once per budget: a row in budget_alerts records it (the unique constraint stops two requests
racing to send the same email). If spending drops back below a level - a transaction deleted or
the budget raised - that row is removed, so crossing the level again sends a new email.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.budget import Budget
from app.models.budget_alert import BudgetAlert
from app.models.user import User
from app.services.alert_context import category_context
from app.services.budget_service import compute_status, expense_spending_by_category
from app.services.email import EmailError, send_email
from app.utils.dates import first_day_of_month
from app.utils.money import ZERO, money

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Trigger:
    """The transaction that caused the check, for the email text (optional)."""

    description: str
    amount: Decimal
    transaction_date: date


@dataclass(frozen=True)
class _Email:
    to: str
    subject: str
    body: str
    alert_id: uuid.UUID


def check_budget_alert(user_id: uuid.UUID, category_id: uuid.UUID, day: date, trigger: Trigger | None = None) -> None:
    """Background task: send an alert if this category's budget for that month just crossed a level."""
    try:
        email = _record_alert(user_id, category_id, first_day_of_month(day), trigger)
    except Exception:  # never let an alert problem surface anywhere
        logger.exception("Budget alert check failed")
        return
    if email is None:
        return
    try:
        send_email(email.to, email.subject, email.body)  # no DB connection held here
    except EmailError as exc:
        logger.warning("Budget alert email not sent: %s", exc)
        _forget_alert(email.alert_id)  # so the next change tries again


def _record_alert(user_id: uuid.UUID, category_id: uuid.UUID, month: date, trigger: Trigger | None) -> _Email | None:
    with SessionLocal() as db:
        budget = db.scalar(select(Budget).where(
            Budget.user_id == user_id, Budget.category_id == category_id, Budget.month == month))
        if budget is None:
            return None
        spent = expense_spending_by_category(db, user_id, month).get(category_id, ZERO)
        _, pct, status = compute_status(budget.amount, spent, budget.alert_threshold)

        # Levels no longer reached are forgotten, so a later crossing alerts again.
        reached = {"exceeded": {"warning", "exceeded"}, "warning": {"warning"}, "ok": set()}[status]
        db.execute(delete(BudgetAlert).where(BudgetAlert.budget_id == budget.id, BudgetAlert.level.not_in(reached)))
        db.commit()
        if status == "ok":
            return None

        user = db.get(User, user_id)
        if user is None or not user.is_active or not user.email_alerts:
            return None
        alert = BudgetAlert(budget_id=budget.id, level=status)
        db.add(alert)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return None  # already emailed for this level
        context = category_context(db, user, budget.category_id, month, include_budget=False)
        subject, body = _compose(user, budget, spent, pct, status, trigger, context.lines)
        return _Email(to=user.email, subject=subject, body=body, alert_id=alert.id)


def _forget_alert(alert_id: uuid.UUID) -> None:
    try:
        with SessionLocal() as db:
            db.execute(delete(BudgetAlert).where(BudgetAlert.id == alert_id))
            db.commit()
    except Exception:
        logger.exception("Couldn't clear an unsent budget alert")


def _compose(user: User, budget: Budget, spent: Decimal, pct: Decimal, status: str, trigger: Trigger | None,
             context: list[str] | None = None) -> tuple[str, str]:
    cur = user.preferred_currency

    def fmt(v: Decimal) -> str:
        return f"{cur} {money(v):,.2f}"

    name, month = budget.category.name, f"{budget.month:%B %Y}"
    limit = money(budget.amount)
    if status == "exceeded":
        subject = f"SpendWise: {name} is over budget for {month}"
        headline = f"You've gone over your {name} budget for {month} by {fmt(spent - limit)}."
    else:
        subject = f"SpendWise: {name} has reached {pct:.0f}% of its budget"
        headline = (f"You've used {pct:.0f}% of your {name} budget for {month}. "
                    f"{fmt(limit - spent)} is left.")
    lines = [
        f"Hi {user.name},",
        "",
        headline,
        "",
        f"  Spent:   {fmt(spent)}",
        f"  Budget:  {fmt(limit)}",
        f"  Used:    {pct:.0f}%",
    ]
    if trigger is not None:
        lines += ["", f"Latest: {trigger.description}, {fmt(trigger.amount)} on {trigger.transaction_date:%d %b %Y}."]
    if context:
        lines += ["", *context]  # usual month for this category, savings goals behind schedule
    lines += [
        "",
        f"See your budgets: {settings.app_url.rstrip('/')}/budgets",
        "",
        "You get this email once when a budget reaches its warning level and once if it goes over.",
        "To stop these emails, turn off budget alerts in SpendWise Settings.",
    ]
    return subject, "\n".join(lines)
