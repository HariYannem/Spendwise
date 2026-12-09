"""Monthly review email: last month's money in one short email, sent on the 1st.

Everything in it is computed by code from the user's data: totals and the change from the month
before, top categories, unusual spending, budgets that went over, goal progress, the biggest
expense, and suggested budgets for the new month.

Optionally (MONTHLY_REVIEW_AI_SUMMARY) the agent's model - free with Ollama - writes a two-sentence
opening from those facts. This runs in the background job, so a slow local model is fine. The
figure guard drops the opening if it contains any amount that isn't in the facts.

``send_due_reviews`` is what the scheduler calls: it sends each user last month's review once.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.enums import TransactionType
from app.models.monthly_review import MonthlyReviewSent
from app.models.savings_goal import SavingsGoal
from app.models.transaction import Transaction
from app.models.user import User
from app.services.budget_service import list_budgets_with_status
from app.services.budget_suggestions import suggest_budgets
from app.services.dashboard_service import category_breakdown, month_totals
from app.services.email import EmailError, send_email
from app.services.goal_service import goal_to_read
from app.utils.dates import add_months, first_day_of_month, month_range
from app.utils.money import ZERO, money

logger = logging.getLogger(__name__)

UNUSUAL_RISE = Decimal("1.5")  # a category at 1.5x its usual is "unusual"
UNUSUAL_MIN = Decimal("1000")  # ...and at least this much more than usual


@dataclass
class Review:
    subject: str
    body: str
    facts: dict = field(default_factory=dict)
    empty: bool = False  # no transactions that month: not worth emailing


def build_review(db: Session, user: User, month: date, ai_summary: bool = False) -> Review:
    month = first_day_of_month(month)
    cur = user.preferred_currency

    def fmt(v: Decimal) -> str:
        return f"{cur} {money(v):,.2f}"

    label = f"{month:%B %Y}"
    t = month_totals(db, user.id, month)
    if t.transaction_count == 0:
        return Review(subject=f"Your SpendWise review for {label}", body="", empty=True)
    prev = month_totals(db, user.id, add_months(month, -1))
    cats = category_breakdown(db, user.id, month, TransactionType.EXPENSE)
    usual = _usual_by_category(db, user.id, month)
    budgets = list_budgets_with_status(db, user.id, month)
    goals = [goal_to_read(g, today=add_months(month, 1))
             for g in db.scalars(select(SavingsGoal).where(SavingsGoal.user_id == user.id).order_by(SavingsGoal.name))]
    biggest = db.scalar(select(Transaction).where(
        Transaction.user_id == user.id, Transaction.transaction_type == TransactionType.EXPENSE.value,
        Transaction.transaction_date >= month, Transaction.transaction_date < month_range(month)[1],
    ).order_by(Transaction.amount.desc()).limit(1))
    next_month = add_months(month, 1)
    suggestions = suggest_budgets(db, user.id, next_month)

    lines: list[str] = [f"Hi {user.name},", "", f"Here's how {label} went.", ""]
    facts: dict = {"month": label, "income": str(t.income), "spent": str(t.expense), "net": str(t.net),
                   "savings_rate_percent": str(t.savings_rate)}

    # Totals
    lines += [f"  Income:      {fmt(t.income)}", f"  Spent:       {fmt(t.expense)}",
              f"  Saved:       {fmt(t.net)}" + (f" ({t.savings_rate}% of income)" if t.income > 0 else "")]
    if prev.expense > 0:
        change = money((t.expense - prev.expense) / prev.expense * 100)
        word = "more" if change > 0 else "less"
        lines.append(f"  vs {add_months(month, -1):%B}:  {abs(change):.0f}% {word} spending than the month before")
        facts["spending_change_vs_previous_month_percent"] = str(change)

    # Top categories
    if cats:
        lines += ["", "Where it went:"]
        for c in cats[:3]:
            lines.append(f"  - {c.name}: {fmt(c.amount)} ({c.percent}%)")
        facts["top_categories"] = [{"name": c.name, "amount": str(c.amount), "percent": str(c.percent)} for c in cats[:3]]

    # Unusual spending
    unusual = [(c, usual[c.category_id]) for c in cats
               if c.category_id in usual and usual[c.category_id] > 0
               and c.amount >= usual[c.category_id] * UNUSUAL_RISE and c.amount - usual[c.category_id] >= UNUSUAL_MIN]
    if unusual:
        lines += ["", "Higher than usual:"]
        for c, avg in unusual[:3]:
            lines.append(f"  - {c.name}: {fmt(c.amount)}, usually about {fmt(avg)} a month")
        facts["higher_than_usual"] = [{"name": c.name, "amount": str(c.amount), "usual": str(avg)} for c, avg in unusual[:3]]

    # Budgets
    if budgets:
        over = [b for b in budgets if b.status == "exceeded"]
        lines += ["", f"Budgets: {len(budgets) - len(over)} of {len(budgets)} stayed within their limit."]
        for b in over:
            lines.append(f"  - {b.category.name}: over by {fmt(b.spent - b.amount)} (spent {fmt(b.spent)} of {fmt(b.amount)})")
        facts["budgets"] = {"total": len(budgets), "over": [
            {"name": b.category.name, "spent": str(b.spent), "budget": str(b.amount), "over_by": str(money(b.spent - b.amount))}
            for b in over]}

    # Goals
    open_goals = [g for g in goals if g.status != "completed"]
    if goals:
        lines += ["", "Savings goals:"]
        for g in goals[:5]:
            tail = "completed" if g.status == "completed" else f"{g.progress_percent}% saved"
            if g.status == "overdue":
                tail += ", past its target date"
            elif g.monthly_required:
                tail += f", {fmt(g.monthly_required)} a month to finish on time"
            lines.append(f"  - {g.name}: {tail}")
        facts["goals"] = [{"name": g.name, "progress_percent": str(g.progress_percent), "status": g.status} for g in goals[:5]]

    if biggest is not None:
        lines += ["", f"Biggest expense: {biggest.description}, {fmt(biggest.amount)} on {biggest.transaction_date:%d %b}."]
        facts["biggest_expense"] = {"description": biggest.description, "amount": str(biggest.amount)}

    # Next month
    if suggestions.available and suggestions.suggestions:
        lines += ["", f"Suggested budgets for {next_month:%B}:"]
        for s in suggestions.suggestions[:5]:
            lines.append(f"  - {s.category.name}: {fmt(s.suggested)}")
        lines.append("  Apply them in one click on the Budgets page (Suggest budgets).")

    lines += ["", f"Open SpendWise: {settings.app_url.rstrip('/')}/dashboard", "",
              "To stop these monthly emails, turn off the monthly review in SpendWise Settings."]

    if ai_summary:
        opening = _ai_opening(facts, user.name)
        if opening:
            lines[2] = opening  # replaces "Here's how <month> went."
    if open_goals:
        facts["open_goals"] = len(open_goals)
    return Review(subject=f"Your SpendWise review for {label}", body="\n".join(lines), facts=facts)


def _usual_by_category(db: Session, user_id: uuid.UUID, month: date) -> dict[uuid.UUID, Decimal]:
    """Average monthly spend per category over the 3 months before ``month`` (months with data)."""
    start = add_months(month, -3)
    rows = db.execute(
        select(Transaction.category_id, func.sum(Transaction.amount),
               func.count(func.distinct(func.date_trunc("month", Transaction.transaction_date))))
        .where(Transaction.user_id == user_id, Transaction.transaction_type == TransactionType.EXPENSE.value,
               Transaction.transaction_date >= start, Transaction.transaction_date < month)
        .group_by(Transaction.category_id)
    ).all()
    return {cid: money(total / n) for cid, total, n in rows if n}


OPENING_PROMPT = """Write a warm, plain two-sentence opening for a personal finance monthly email to {name}.
Use only these facts. Mention at most two figures, copied exactly. No advice lists, no greeting, no sign-off.

Facts: {facts}"""


def _ai_opening(facts: dict, name: str) -> str | None:
    """A two-sentence opening from the model, or None (model off, failed, or used a figure not in the facts)."""
    if not settings.monthly_review_ai_summary:
        return None
    from app.services.ai import client as ai_client
    from app.services.ai.agent import ungrounded_figures

    facts_json = json.dumps(facts)
    try:
        provider = ai_client.get_agent_provider()
        convo = provider.chat_start("You write short, friendly, accurate notes about money.",
                                    [{"role": "user", "content": OPENING_PROMPT.format(name=name, facts=facts_json)}])
        step = provider.chat_step(convo, [])
    except Exception as exc:  # model off, not downloaded, slow...: the email goes without it
        logger.info("Monthly review opening skipped: %s", exc)
        return None
    text = " ".join(step.text.split())
    if not text or step.tool_calls or len(text) > 400 or ungrounded_figures(text, [facts_json]):
        return None
    return text


# --- the scheduled job --------------------------------------------------------------------


def send_due_reviews(today: date | None = None) -> int:
    """Send last month's review to every user who should get it and hasn't. Returns how many were sent.

    Only runs in the first MONTHLY_REVIEW_SEND_DAYS days of a month (so a review is never weeks late).
    """
    today = today or date.today()
    if today.day > settings.monthly_review_send_days:
        return 0
    month = add_months(first_day_of_month(today), -1)
    with SessionLocal() as db:
        user_ids = db.scalars(
            select(User.id).where(User.is_active.is_(True), User.monthly_review.is_(True))
            .where(~select(MonthlyReviewSent.id).where(
                MonthlyReviewSent.user_id == User.id, MonthlyReviewSent.month == month).exists())
            .where(select(Transaction.id).where(
                Transaction.user_id == User.id, Transaction.transaction_date >= month,
                Transaction.transaction_date < month_range(month)[1]).exists())
        ).all()
    sent = 0
    for user_id in user_ids:
        try:
            if send_review(user_id, month):
                sent += 1
        except Exception:
            logger.exception("Monthly review for %s failed", user_id)
    if sent:
        logger.info("Sent %d monthly review(s) for %s", sent, f"{month:%B %Y}")
    return sent


def send_review(user_id: uuid.UUID, month: date, force: bool = False) -> bool:
    """Send one user's review for ``month``. Without ``force`` each month is sent at most once."""
    month = first_day_of_month(month)
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user is None:
            return False
        record: MonthlyReviewSent | None = None
        if not force:
            record = MonthlyReviewSent(user_id=user_id, month=month)
            db.add(record)
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
                return False  # another worker already sent it
        review = build_review(db, user, month, ai_summary=False)
        to = user.email
    if review.empty:
        return False
    if settings.monthly_review_ai_summary:
        # The model call can take minutes on a laptop: done with no DB connection held.
        opening = _ai_opening(review.facts, review.body.split(",", 1)[0].removeprefix("Hi "))
        if opening:
            body_lines = review.body.split("\n")
            body_lines[2] = opening
            review.body = "\n".join(body_lines)
    try:
        send_email(to, review.subject, review.body)
    except EmailError as exc:
        logger.warning("Monthly review email not sent: %s", exc)
        if record is not None:
            with SessionLocal() as db:
                db.execute(delete(MonthlyReviewSent).where(MonthlyReviewSent.id == record.id))
                db.commit()  # try again on the next run
        return False
    return True
