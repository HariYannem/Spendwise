"""Assistant actions: the assistant *proposes* changes, the user confirms them on the page.

Nothing here writes to the database. Each ``propose_*`` function checks its inputs (the category
or goal exists and belongs to the user, the amount and date are valid) and returns a
``ProposedAction``: a human-readable card plus the exact request the page sends to an *existing*
endpoint (POST /transactions, POST or PATCH /budgets, POST /goals/{id}/contribute) when the user
clicks Confirm. So every save goes through the same validation, ownership checks and tests as
the normal forms, and a model mistake costs one click on Cancel.

Also here: two higher-level read lookups that do the reasoning in code, so a small local model
only has to choose a lookup and phrase the result:
  compare_category_with_budget - spending vs budget per month, already compared;
  check_affordability          - what's left this month after expected spending and savings goals.

And ``quick_action``: simple single commands ("add 450 swiggy yesterday", "set food budget to 8000",
"put 2000 in my Goa trip goal") are understood by rules - instant, free, no model needed.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.budget import Budget
from app.models.category import Category
from app.models.enums import PaymentMethod, TransactionType
from app.models.savings_goal import SavingsGoal
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.ai import ProposedAction, UndoStep
from app.services.ai.chat import ToolInputError
from app.services.category_service import accessible_categories_filter
from app.services.goal_service import goal_to_read
from app.services.ml.advice import affordability
from app.services.tag_service import build_summary, find_tag_by_name
from app.utils.dates import add_months, days_in_month, first_day_of_month, month_range
from app.utils.money import ZERO, money

MAX_AMOUNT = Decimal("9999999999.99")
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_WORD_RE = re.compile(r"[a-z]+")
_GENERIC = frozenset("and the my of for other expense expenses income".split())


# --- input helpers -------------------------------------------------------------------------


def _amount(value: Any) -> Decimal:
    try:
        amount = Decimal(str(value).replace(",", "").strip())
    except (InvalidOperation, AttributeError):
        raise ToolInputError("amount must be a number, e.g. 450 or 450.50") from None
    if amount <= 0 or amount > MAX_AMOUNT:
        raise ToolInputError("amount must be more than 0")
    return money(amount)


def _month(value: Any, today: date) -> date:
    if value in (None, ""):
        return first_day_of_month(today)
    if not isinstance(value, str) or not MONTH_RE.match(value):
        raise ToolInputError("month must be YYYY-MM")
    y, m = value.split("-")
    return date(int(y), int(m), 1)


def _day(value: Any, today: date) -> date:
    if value in (None, ""):
        return today
    try:
        d = date.fromisoformat(str(value))
    except ValueError:
        raise ToolInputError("date must be YYYY-MM-DD") from None
    if d > today + timedelta(days=366) or d.year < 2000:
        raise ToolInputError("date is out of range")
    return d


def _words(text: str) -> set[str]:
    return {w for w in _WORD_RE.findall(text.lower()) if w not in _GENERIC and len(w) >= 3}


def find_category(db: Session, user_id: uuid.UUID, name: str, ttype: str | None = None) -> Category:
    """Category by name: exact (any case), then contained ("food" -> Food & Dining), then shared words."""
    query = select(Category).where(accessible_categories_filter(user_id))
    if ttype:
        query = query.where(Category.transaction_type == ttype)
    cats = db.scalars(query).all()
    wanted = str(name or "").strip().lower()
    if not wanted:
        raise ToolInputError("category is required")
    for c in cats:
        if c.name.lower() == wanted:
            return c
    contained = [c for c in cats if wanted in c.name.lower() or c.name.lower() in wanted]
    if len(contained) == 1:
        return contained[0]
    scored = sorted(((len(_words(c.name) & _words(wanted)), c) for c in cats), key=lambda x: -x[0])
    if scored and scored[0][0] > 0 and (len(scored) == 1 or scored[1][0] < scored[0][0]):
        return scored[0][1]
    choices = ", ".join(sorted(c.name for c in cats))
    raise ToolInputError(f"No single category matches '{name}'. Choose one of: {choices}")


def find_goal(db: Session, user_id: uuid.UUID, name: str) -> SavingsGoal:
    goals = db.scalars(select(SavingsGoal).where(SavingsGoal.user_id == user_id)).all()
    wanted = str(name or "").strip().lower()
    for g in goals:
        if g.name.lower() == wanted:
            return g
    matches = [g for g in goals if wanted and (wanted in g.name.lower() or _words(g.name) & _words(wanted))]
    if len(matches) == 1:
        return matches[0]
    choices = ", ".join(sorted(g.name for g in goals)) or "none yet"
    raise ToolInputError(f"No single savings goal matches '{name}'. The goals are: {choices}")


def _fmt(user: User, value: Decimal) -> str:
    return f"{user.preferred_currency} {money(value):,.2f}"


# --- proposals (nothing is saved) ----------------------------------------------------------


def propose_transaction(db: Session, user: User, args: dict[str, Any], today: date) -> ProposedAction:
    ttype = args.get("transaction_type") or "expense"
    if ttype not in ("income", "expense"):
        raise ToolInputError("transaction_type must be income or expense")
    amount = _amount(args.get("amount"))
    description = " ".join(str(args.get("description") or "").split())[:255]
    if not description:
        raise ToolInputError("description is required, e.g. the merchant or what it was for")
    category = find_category(db, user.id, args.get("category"), ttype)
    when = _day(args.get("date"), today)
    method = args.get("payment_method") or None
    if method is not None and method not in {m.value for m in PaymentMethod}:
        raise ToolInputError(f"payment_method must be one of: {', '.join(m.value for m in PaymentMethod)}")
    details = [f"{_fmt(user, amount)} · {description}", f"{category.name} · {when:%d %b %Y}"]
    if method:
        details[-1] += f" · {method.replace('_', ' ').upper() if method == 'upi' else method.replace('_', ' ').title()}"
    body: dict[str, Any] = {"category_id": str(category.id), "description": description, "amount": str(amount),
                            "transaction_type": ttype, "transaction_date": when.isoformat(), "payment_method": method}
    notes = " ".join(str(args.get("notes") or "").split())[:1000]
    if notes:
        body["notes"] = notes
    return ProposedAction(
        kind="add_transaction",
        title="Add income" if ttype == "income" else "Add expense",
        details=details,
        method="POST",
        path="/transactions",
        body=body,
        # A caller may pass a fixed key (statement import: same row -> same key -> never saved twice).
        idempotency_key=str(args.get("idempotency_key") or uuid.uuid4()),
        undo=UndoStep(method="DELETE", path="/transactions/{id}"),
    )


def propose_budget(db: Session, user: User, args: dict[str, Any], today: date) -> ProposedAction:
    amount = _amount(args.get("amount"))
    category = find_category(db, user.id, args.get("category"), TransactionType.EXPENSE.value)
    month = _month(args.get("month"), today)
    existing = db.scalar(select(Budget).where(
        Budget.user_id == user.id, Budget.category_id == category.id, Budget.month == month))
    label = f"{category.name} · {month:%B %Y}"
    if existing is not None:
        return ProposedAction(
            kind="set_budget", title="Change budget",
            details=[label, f"{_fmt(user, existing.amount)} → {_fmt(user, amount)}"],
            method="PATCH", path=f"/budgets/{existing.id}", body={"amount": str(amount)},
            undo=UndoStep(method="PATCH", path=f"/budgets/{existing.id}", body={"amount": str(money(existing.amount))}),
        )
    return ProposedAction(
        kind="set_budget", title="Set budget", details=[label, _fmt(user, amount)],
        method="POST", path="/budgets",
        body={"category_id": str(category.id), "month": f"{month:%Y-%m}", "amount": str(amount)},
        undo=UndoStep(method="DELETE", path="/budgets/{id}"),
    )


def propose_goal_deposit(db: Session, user: User, args: dict[str, Any], today: date) -> ProposedAction:
    amount = _amount(args.get("amount"))
    goal = find_goal(db, user.id, args.get("goal"))
    after = money(goal.current_amount) + amount
    return ProposedAction(
        kind="goal_deposit", title="Add to savings goal",
        details=[goal.name, f"+{_fmt(user, amount)} → saved {_fmt(user, after)} of {_fmt(user, goal.target_amount)}"],
        method="POST", path=f"/goals/{goal.id}/contribute", body={"amount": str(amount), "action": "deposit"},
        undo=UndoStep(method="POST", path=f"/goals/{goal.id}/contribute", body={"amount": str(amount), "action": "withdraw"}),
    )


def propose_goal(db: Session, user: User, args: dict[str, Any], today: date) -> ProposedAction:
    """A new savings goal: name, target amount, optional target date (POST /goals)."""
    amount = _amount(args.get("amount"))
    name = " ".join(str(args.get("name") or "").split()).strip(" .,!-")[:100]
    if not name:
        raise ToolInputError("name is required, e.g. Goa trip")
    name = name[0].upper() + name[1:]
    existing = db.scalars(select(SavingsGoal.name).where(SavingsGoal.user_id == user.id)).all()
    if any(n.lower() == name.lower() for n in existing):
        raise ToolInputError(f"You already have a savings goal called {name}.")
    target_date = args.get("target_date")
    when = None
    if target_date:
        when = _day(target_date, today)
        if when <= today:
            raise ToolInputError("target date must be in the future")
    details = [name, f"Target {_fmt(user, amount)}" + (f" by {when:%d %b %Y}" if when else "")]
    body: dict[str, Any] = {"name": name, "target_amount": str(amount)}
    if when:
        body["target_date"] = when.isoformat()
    return ProposedAction(kind="create_goal", title="New savings goal", details=details,
                          method="POST", path="/goals", body=body,
                          undo=UndoStep(method="DELETE", path="/goals/{id}"))


PROPOSERS = {
    "propose_transaction": propose_transaction,
    "propose_budget": propose_budget,
    "propose_goal_deposit": propose_goal_deposit,
}


# --- higher-level read lookups (reasoning done in code) -------------------------------------


def compare_category_with_budget(db: Session, user: User, args: dict[str, Any], today: date) -> tuple[dict, str]:
    category = find_category(db, user.id, args.get("category"), TransactionType.EXPENSE.value)
    months = args.get("months") or 3
    if not isinstance(months, int) or not 1 <= months <= 12:
        raise ToolInputError("months must be between 1 and 12")
    end = _month(args.get("end_month"), today)
    rows = []
    for i in range(months - 1, -1, -1):
        m = add_months(end, -i)
        start, stop = month_range(m)
        spent = money(db.scalar(select(func.sum(Transaction.amount)).where(
            Transaction.user_id == user.id, Transaction.category_id == category.id,
            Transaction.transaction_type == TransactionType.EXPENSE.value,
            Transaction.transaction_date >= start, Transaction.transaction_date < stop)))
        budget = db.scalar(select(Budget.amount).where(
            Budget.user_id == user.id, Budget.category_id == category.id, Budget.month == m))
        row: dict[str, Any] = {"month": f"{m:%Y-%m}", "spent": str(spent)}
        if budget is None:
            row["budget"] = None
            row["result"] = "no budget set"
        else:
            budget = money(budget)
            diff = money(abs(spent - budget))
            row["budget"] = str(budget)
            row["result"] = f"over budget by {diff}" if spent > budget else f"under budget by {diff}"
        if m == first_day_of_month(today):
            row["note"] = "month in progress"
        rows.append(row)
    over = sum(1 for r in rows if r["result"].startswith("over"))
    data = {"category": category.name, "months": rows,
            "summary": f"over budget in {over} of {sum(1 for r in rows if r['budget'])} months with a budget"}
    return data, f"{category.name} spending vs budget, {rows[0]['month']} to {rows[-1]['month']}"


def check_affordability(db: Session, user: User, args: dict[str, Any], today: date) -> tuple[dict, str]:
    price = _amount(args.get("amount"))
    a = affordability(db, user, today, price)
    goals = [goal_to_read(g) for g in db.scalars(select(SavingsGoal).where(SavingsGoal.user_id == user.id)).all()]
    goal_monthly = money(sum((g.monthly_required or ZERO) for g in goals if g.status != "completed"))
    left = a["left"]
    after = money(left - price)
    after_goals = money(after - goal_monthly)
    if a["income"] == 0:
        verdict = "unknown: no income recorded yet"
    elif after_goals >= 0 and price <= left * Decimal("0.5"):
        verdict = "yes, comfortably, even after this month's savings goal amounts"
    elif after_goals >= 0:
        verdict = "yes, but tight, after this month's savings goal amounts"
    elif after >= 0:
        verdict = "only by skipping part of this month's savings goal amounts"
    else:
        verdict = "no, not this month"
    data = {
        "price": str(price), "verdict": verdict,
        "income_this_month": str(a["income"]), "income_basis": a["income_source"],
        "expected_spending_this_month": str(a["expected"]), "left_before_purchase": str(left),
        "left_after_purchase": str(after),
        "savings_goals_needed_per_month": str(goal_monthly), "left_after_purchase_and_goals": str(after_goals),
        "days_left_in_month": a["days_left"],
    }
    return data, f"Affordability of {_fmt(user, price)} this month, including savings goals"


def get_tag_summary(db: Session, user: User, args: dict[str, Any], today: date) -> tuple[dict, str]:
    name = args.get("tag")
    if not isinstance(name, str) or not name.strip():
        raise ToolInputError("tag is required")
    tag = find_tag_by_name(db, user.id, name)
    if tag is None:
        raise ToolInputError(f"No tag named '{name}'")
    s = build_summary(db, user.id, tag)
    data = {
        "tag": tag.name,
        "is_trip": tag.is_trip,
        "trip_dates": f"{tag.start_date.isoformat()} to {tag.end_date.isoformat()}" if tag.is_trip else None,
        "total_spent": str(s.total_spent),
        "total_income": str(s.total_income),
        "expense_count": s.expense_count,
        "days": s.days,
        "spent_per_day": str(s.per_day),
        "budget": str(money(tag.budget)) if tag.budget is not None else None,
        "budget_remaining": str(s.budget_remaining) if s.budget_remaining is not None else None,
        "budget_percent_used": str(s.budget_percent) if s.budget_percent is not None else None,
        "by_category": [{"category": c.name, "amount": str(c.amount), "percent": str(c.percent)} for c in s.by_category],
        "biggest_expenses": [
            {"date": t.transaction_date.isoformat(), "description": t.description, "category": t.category.name,
             "amount": str(t.amount)}
            for t in s.top_expenses
        ],
    }
    return data, f'Transactions tagged "{tag.name}"'


READERS = {
    "get_tag_summary": get_tag_summary,
    "compare_category_with_budget": compare_category_with_budget,
    "check_affordability": check_affordability,
}


# --- quick actions: simple single commands, understood by rules ------------------------------

_Q_WORDS = re.compile(r"^\s*(how|what|when|where|which|who|why|did|do|does|can|could|should|is|are|am|will|show|list)\b", re.I)
_ADD_TX = re.compile(r"^\s*(?:please\s+)?(?:add|record|log|note|track|enter)\b|^\s*i\s+(?:just\s+)?(?:paid|spent|bought|got|received)\b|^\s*(?:received|got\s+paid|earned|spent|paid|bought)\b", re.I)
_SET_BUDGET = re.compile(
    r"^\s*(?:please\s+)?(?:set|change|update|make|put)\s+(?:my\s+|the\s+)?(?P<cat>.+?)\s+budget\s+"
    r"(?:to|at|as|=|of)\s*(?:rs\.?|inr|₹)?\s*(?P<amt>\d[\d,]*(?:\.\d{1,2})?)\s*(?P<k>k\b)?(?P<rest>.*)$", re.I)
_GOAL_DEPOSIT = re.compile(
    r"^\s*(?:please\s+)?(?:add|put|move|deposit|save|transfer)\s+(?:rs\.?|inr|₹)?\s*(?P<amt>\d[\d,]*(?:\.\d{1,2})?)\s*(?P<k>k\b)?\s*(?:/-)?\s*"
    r"(?:rupees\s+|rs\.?\s+)?(?:to|into|in|towards|toward|for)\s+(?:my\s+|the\s+)?(?P<goal>.+?)\s*(?:savings\s+)?(?:goal|fund)?\s*[.!]?\s*$", re.I)
# "add 1000 to each goal", "put 500 in all my savings goals"
_EACH_GOAL = re.compile(
    r"^\s*(?:please\s+)?(?:add|put|move|deposit|save|transfer)\s+(?:rs\.?|inr|₹)?\s*(?P<amt>\d[\d,]*(?:\.\d{1,2})?)\s*(?P<k>k\b)?\s*(?:/-)?\s*"
    r"(?:rupees\s+|rs\.?\s+)?(?:to|into|in|towards|toward|for)\s+(?:each|every|all)\b(?:\s+of)?(?:\s+(?:my|the))?\s+(?:savings?\s+)?goals?\b\s*[.!]?\s*$",
    re.I)
_DEPOSIT_VERB = re.compile(r"^\s*(?:please\s+)?(?:add|put|move|deposit|save|transfer)\b", re.I)
_EACH_WORD = re.compile(r"\b(?:each|every|all|both)\b", re.I)
# "add 5000 ...": an amount right after the verb means money going INTO a goal, never a new goal
_DEPOSIT_SHAPE = re.compile(
    r"^\s*(?:please\s+)?(?:add|put|move|deposit|save|transfer)\s+(?:rs\.?|inr|₹)?\s*\d", re.I)


def _is_each_goal(text: str) -> bool:
    """Any wording of "add 5000 to each/all/every goal": "add 5000 each to all savings goals",
    "put 5k in every goal", "add 1000 in each and all goals"."""
    return bool(_DEPOSIT_VERB.search(text) and _GOAL_WORD.search(text) and _EACH_WORD.search(text)
                and _amount_count(text) == 1)
# "add 40000/- budget for food in dec", "create a budget of 5k for shopping next month"
_ADD_BUDGET = re.compile(
    r"^\s*(?:please\s+)?(?:add|create|set|make|put)\s+(?:a\s+|an\s+)?(?:budget\s+of\s+)?(?:rs\.?|inr|₹)?\s*"
    r"(?P<amt>\d[\d,]*(?:\.\d{1,2})?)\s*(?P<k>k\b)?\s*(?:/-)?\s*(?:rs\.?|rupees|inr)?\s*(?:budget\s*)?"
    r"(?:for|on|to)\s+(?P<rest>.+)$", re.I)
_MONTH_WORDS = re.compile(
    r"\b(?:for|in|of|the|this|next|last|month|jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|"
    r"aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?|budget|\d{4})\b", re.I)
_AMOUNTS = re.compile(r"\d[\d,]*(?:\.\d+)?")
_DATES = re.compile(r"\b\d{4}-\d{1,2}-\d{1,2}\b|\b\d{1,2}[/-]\d{1,2}(?:[/-]\d{2,4})?\b|\b\d{1,2}\s*(?:st|nd|rd|th)\b"
                    r"|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?,?\s+(?:19|20)\d{2}\b", re.I)


def _amount_count(text: str) -> int:
    """Numbers that look like money: dates ("6th", "6/12", "2026-12-06") and years are not counted."""
    return len(_AMOUNTS.findall(_DATES.sub(" ", text)))
_SPENT_INSIDE = re.compile(r"\b(?:and\s+|,\s*)?(?:spent|paid|purchased)\b", re.I)
_LEAD_FILLER = re.compile(r"^(?:i\s+|we\s+)?(?:went\s+to|had|did|got)\s+", re.I)
_VAGUE = frozenset("transaction transactions expense entry new payment item something rupees rs inr".split())


def _k(amount: str, k: str | None) -> str:
    value = Decimal(amount.replace(",", ""))
    return str(value * 1000 if k else value)


def _month_from_text(rest: str, today: date) -> str | None:
    rest = rest.lower()
    if "next month" in rest:
        return f"{add_months(first_day_of_month(today), 1):%Y-%m}"
    for i, name in enumerate(("january", "february", "march", "april", "may", "june", "july", "august",
                              "september", "october", "november", "december"), start=1):
        if name in rest or re.search(rf"\b{name[:3]}\b", rest):
            year = today.year + (1 if i < today.month and "last" not in rest else 0)
            return f"{year}-{i:02d}"
    return None


def budget_missing_category(text: str) -> str | None:
    """For "add 40000 budget for dec" (no category): a question asking which category, else None."""
    m = _ADD_BUDGET.search(text)
    if m is None or _Q_WORDS.search(text):
        return None
    if " ".join(_MONTH_WORDS.sub(" ", m["rest"]).split()).strip(" .,!"):
        return None
    amount = Decimal(_k(m["amt"], m["k"]))
    return (f"Which category should the {amount:,.2f} budget be for? For example: "
            f'"add {m["amt"]}{m["k"] or ""} budget for Food & Dining{" " + m["rest"].strip() if m["rest"].strip() else ""}".')


def _is_spending_statement(text: str) -> bool:
    """ "Went to Kashi last week and spent 15000/-": a statement about money spent, not a question."""
    return bool(_SPENT_INSIDE.search(text)) and _amount_count(text) >= 1 and not text.strip().endswith("?")


def _same_day_last_month(today: date) -> date:
    first = add_months(first_day_of_month(today), -1)
    return first.replace(day=min(today.day, days_in_month(first)))


def _relative_date(text: str, today: date) -> tuple[date | None, str | None, str]:
    """Dates the parser doesn't know: "last week" (7 days ago), "last month" (same day last month).
    Returns (date, the phrase used, text without the phrase)."""
    for phrase, when in (
        (r"\blast\s+week(?:end)?\b", today - timedelta(days=7)),
        (r"\blast\s+month\b", _same_day_last_month(today)),
        (r"\bearlier\s+this\s+week\b", today - timedelta(days=min(today.weekday(), 3) or 1)),
    ):
        if m := re.search(phrase, text, re.I):
            return when, m.group(0), (text[: m.start()] + " " + text[m.end():]).strip()
    return None, None, text


_TRIP = re.compile(r"\b(?:went\s+to|trip|travel(?:led|ed)?|visited|vacation|holiday|tour)\b", re.I)


def _pick_category(db: Session, user: User, text: str, description: str, ttype: str,
                   suggested: str | None) -> tuple[str | None, str | None]:
    """(category name, note for the card). A category the user names wins over the model's guess."""
    for source in (description, text):
        for word in sorted(_words(source), key=len, reverse=True):
            try:
                return find_category(db, user.id, word, ttype).name, None
            except ToolInputError:
                continue
    if ttype == "expense" and _TRIP.search(text):
        try:
            return find_category(db, user.id, "Travel", ttype).name, None
        except ToolInputError:
            pass
    if suggested:
        return suggested, None
    fallback = "Other Expense" if ttype == "expense" else "Other Income"
    try:
        return find_category(db, user.id, fallback, ttype).name, "Category wasn't clear, so it's Other. Press Edit to change it."
    except ToolInputError:
        return None, None


_GOAL_WORD = re.compile(r"\bgoals?\b", re.I)
_CREATE_GOAL_VERB = re.compile(
    r"^\s*(?:please\s+)?(?:add|create|new|start|make|set\s*up|open|i\s+want\s+to\s+save\s+for|save\s+for)\b", re.I)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_GOAL_BY = re.compile(
    r"\b(?:by|before|until|till|in|within)\s+(?:(?P<n>\d{1,2})\s+months?|(?P<iso>\d{4}-\d{2}-\d{2})|"
    r"(?:the\s+end\s+of\s+)?(?P<mon>(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*)\.?(?:\s+(?P<year>(?:19|20)\d{2}))?)\b",
    re.I)
_GOAL_FILLER = re.compile(
    r"(?:rs\.?|inr|₹|/-)|\b(?:please|i|want|to|save|saving|savings|for|a|an|"
    r"my|the|goal|goals|called|named|with|amount|target|of|worth|rupees|k)\b", re.I)


def _goal_target_date(text: str, today: date) -> tuple[date | None, str]:
    """ "by May 2027", "in 6 months", "by 2027-05-01" -> (date, text without that phrase)."""
    m = _GOAL_BY.search(text)
    if m is None:
        return None, text
    rest = (text[: m.start()] + " " + text[m.end():]).strip()
    if m["n"]:
        return add_months(today, int(m["n"])), rest
    if m["iso"]:
        try:
            return date.fromisoformat(m["iso"]), rest
        except ValueError:
            return None, text
    month = _MONTHS.index(m["mon"][:3].lower()) + 1
    year = int(m["year"]) if m["year"] else today.year + (1 if month <= today.month else 0)
    return date(year, month, 1), rest


def _goal_command(db: Session, user: User, text: str, today: date) -> ProposedAction | str | None:
    """A message about a savings goal: a deposit or new-goal card, or a short explanation of what's
    missing. Never a transaction ("add goa trip to savings goal with 50000" is not an expense)."""
    when, rest = _goal_target_date(text, today)
    if _amount_count(rest) != 1:
        return None
    amounts = _AMOUNTS.findall(_DATES.sub(" ", rest))
    k = re.search(r"\d\s*k\b", rest, re.I)
    amount = _k(amounts[0], "k" if k else None)
    goals = db.scalars(select(SavingsGoal.name).where(SavingsGoal.user_id == user.id)).all()
    if (m := _GOAL_DEPOSIT.search(text)) and not _GOAL_FILLER.sub(" ", m["goal"]).strip():
        m = None  # "add 5000 to savings goal": no goal named; asked below
    if m:
        try:
            return propose_goal_deposit(db, user, {"goal": m["goal"], "amount": _k(m["amt"], m["k"])}, today)
        except ToolInputError:
            names = ", ".join(sorted(goals)) or "none yet"
            return (f"I couldn't find a savings goal called \"{m['goal'].strip()}\" (your goals: {names}). "
                    f"To create it, say: \"create a {m['goal'].strip()} goal of {amounts[0]}\".")
    if _is_each_goal(text):
        return None  # handled by goal_deposits; never a goal called "Each all"
    if not _CREATE_GOAL_VERB.search(rest) or _DEPOSIT_SHAPE.search(rest):
        if _DEPOSIT_SHAPE.search(rest):
            names = ", ".join(sorted(goals)) or "none yet"
            return (f"Which goal should the money go to? Your goals: {names}. "
                    f"For example: \"add {amounts[0]} to my {sorted(goals)[0] if goals else 'Goa trip'} goal\", "
                    f"or \"add {amounts[0]} to each goal\".")
        return None
    amt_re = re.escape(amounts[0]) + r"\s*k?\b"
    rest = _CREATE_GOAL_VERB.sub(" ", rest, count=1)  # the leading verb only: "new laptop" keeps "new"
    rest = re.sub(r"^\s*(?:a\s+|an\s+)?(?:new\s+)?(?:savings?\s+)?goal\b", " ", rest, flags=re.I)
    name = " ".join(_GOAL_FILLER.sub(" ", re.sub(amt_re, " ", rest, count=1, flags=re.I)).split())
    try:
        return propose_goal(db, user, {"name": name, "amount": amount,
                                       "target_date": when.isoformat() if when else None}, today)
    except ToolInputError as exc:
        if "already have" in str(exc):
            return f"{exc} To add money to it, say: \"add {amounts[0]} to my {name} goal\"."
        return f"To create a savings goal, give it a name and a target, for example: \"create a Goa trip goal of 50000 by May 2027\". ({exc})"


def goal_deposits(db: Session, user: User, text: str, today: date | None = None) -> list[ProposedAction] | None:
    """Money for several goals in one message, one card each (so Confirm all works):
    "add 1000 to each goal", "add 2000 to laptop and 3000 to dyson". None if it isn't that."""
    today = today or date.today()
    if _Q_WORDS.search(text) or text.strip().endswith("?"):
        return None
    try:
        m = _EACH_GOAL.search(text)
        if m is None and _is_each_goal(text):
            m = {"amt": _AMOUNTS.findall(_DATES.sub(" ", text))[0], "k": "k" if re.search(r"\d\s*k\b", text, re.I) else None}
        if m:
            goals = db.scalars(select(SavingsGoal).where(SavingsGoal.user_id == user.id)
                               .order_by(SavingsGoal.created_at)).all()
            open_goals = [g for g in goals if money(g.current_amount) < money(g.target_amount)]
            if not open_goals:
                return None
            amount = _k(m["amt"], m["k"])
            return [propose_goal_deposit(db, user, {"goal": g.name, "amount": amount}, today) for g in open_goals]
        if _amount_count(text) < 2 or not _DEPOSIT_VERB.search(text):
            return None
        parts = [p for p in re.split(r"\s*(?:,|;|\band\b|&)\s*", text.strip(), flags=re.I) if p.strip()]
        actions = []
        for part in parts:
            if not _DEPOSIT_VERB.search(part):
                part = "add " + part  # "and 3000 to dyson" carries the first verb
            m = _GOAL_DEPOSIT.search(part)
            if m is None:
                return None
            actions.append(propose_goal_deposit(db, user, {"goal": m["goal"], "amount": _k(m["amt"], m["k"])}, today))
        return actions if len(actions) >= 2 else None
    except ToolInputError:
        return None  # a goal that doesn't exist: goal_clarification explains


def goal_clarification(db: Session, user: User, text: str, today: date | None = None) -> str | None:
    """For a goal message that didn't become a card: what's missing, so it never turns into an expense."""
    if not _GOAL_WORD.search(text) or _Q_WORDS.search(text) or text.strip().endswith("?"):
        return None
    each = _EACH_GOAL.search(text) or _is_each_goal(text)
    if each or (_DEPOSIT_VERB.search(text) and _amount_count(text) >= 2):
        names = db.scalars(select(SavingsGoal.name).where(SavingsGoal.user_id == user.id)
                           .order_by(SavingsGoal.name)).all()
        if not names:
            return "You don't have any savings goals yet. Create one first, e.g. \"create a Goa trip goal of 50000\"."
        if each:
            return "All your savings goals are already complete, so there's nothing to add money to."
        return (f"I couldn't match every goal in that message. Your goals are: {', '.join(names)}. "
                f"Try: \"add 2000 to {names[0]} and 3000 to {names[-1]}\".")
    result = _goal_command(db, user, text, today or date.today())
    return result if isinstance(result, str) else None


def looks_like_command(text: str) -> bool:
    if _Q_WORDS.search(text) or _amount_count(text) == 0:
        return False  # questions, and talk like "I spent too much this month", aren't things to record
    return bool(_ADD_TX.search(text) or _SET_BUDGET.search(text) or _GOAL_DEPOSIT.search(text)
                or _is_spending_statement(text))


def quick_action(db: Session, user: User, text: str, today: date | None = None) -> ProposedAction | None:
    """A proposal for one simple command, or None (not a command, several commands, or unclear)."""
    today = today or date.today()
    if _Q_WORDS.search(text) or text.strip().endswith("?"):
        return None
    if _GOAL_WORD.search(text) and "budget" not in text.lower():
        try:
            result = _goal_command(db, user, text, today)
        except ToolInputError:
            return None
        return result if isinstance(result, ProposedAction) else None  # never a transaction
    if _amount_count(text) != 1:
        return None
    if " and " in text.lower() and re.search(r"\band\s+(?:set|add|put|move|change)\b", text, re.I):
        return None  # several actions in one sentence: leave it to the agent
    try:
        if m := _SET_BUDGET.search(text):
            return propose_budget(db, user, {"category": m["cat"], "amount": _k(m["amt"], m["k"]),
                                             "month": _month_from_text(m["rest"], today)}, today)
        if "budget" in text.lower():
            # Never read a budget request as a transaction. Without a category, ask (return None).
            m = _ADD_BUDGET.search(text)
            if m is None:
                return None
            category = " ".join(_MONTH_WORDS.sub(" ", m["rest"]).split()).strip(" .,!")
            if not category:
                return None
            return propose_budget(db, user, {"category": category, "amount": _k(m["amt"], m["k"]),
                                             "month": _month_from_text(m["rest"], today)}, today)
        if (m := _GOAL_DEPOSIT.search(text)) and db.scalar(
                select(func.count()).select_from(SavingsGoal).where(SavingsGoal.user_id == user.id)):
            try:
                return propose_goal_deposit(db, user, {"goal": m["goal"], "amount": _k(m["amt"], m["k"])}, today)
            except ToolInputError:
                pass  # "add 450 to food" is a transaction, not a goal
        if _ADD_TX.search(text) or _is_spending_statement(text):
            from app.services.ai.parse_entry import parse_transaction

            cleaned = _ADD_TX.sub("", text, count=1)
            cleaned = _SPENT_INSIDE.sub(" ", cleaned)  # "...and spent 15000" -> "... 15000"
            guessed, phrase, cleaned = _relative_date(cleaned, today)
            parsed = parse_transaction(db, user, cleaned, today)
            if parsed.amount is None:
                return None
            description = _LEAD_FILLER.sub("", parsed.description).strip() or parsed.description
            if not _words(description) - _VAGUE:
                return None  # "add a transaction for 500": nothing says what it was for
            category_name, category_note = _pick_category(
                db, user, text, description, parsed.transaction_type.value,
                parsed.category.name if parsed.category else None)
            if category_name is None:
                return None
            when = guessed if (guessed and parsed.transaction_date in (None, today)) else (parsed.transaction_date or today)
            action = propose_transaction(db, user, {
                "transaction_type": parsed.transaction_type.value, "amount": str(parsed.amount),
                "description": description, "category": category_name,
                "date": when.isoformat(),
                "payment_method": parsed.payment_method.value if parsed.payment_method else None,
            }, today)
            if guessed and when == guessed:
                action.details.append(f'Date guessed from "{phrase}". Press Edit to change it.')
            if category_note:
                action.details.append(category_note)
            return action
    except ToolInputError:
        return None
    return None
