"""SW-14: read-only chat assistant over the user's own finances.

Questions are answered by SpendWise's own assistant (app/services/ml/assistant.py):
an intent model we trained plus rules, using the data helpers below. Every helper
is scoped to the logged-in user and nothing can be created or changed.
"""

from __future__ import annotations

import json
import re
from datetime import date
from decimal import Decimal
from typing import Any, Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.category import Category
from app.models.enums import TransactionType
from app.models.savings_goal import SavingsGoal
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.ai import ChatMessage, ChatResponse
from app.services.budget_service import list_budgets_with_status
from app.services.category_service import accessible_categories_filter
from app.services.dashboard_service import category_breakdown, month_totals, monthly_trend
from app.services.goal_service import goal_to_read
from app.utils.dates import add_months, format_month
from app.utils.money import ZERO, money

MAX_TX_RESULTS = 50
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

class ToolInputError(ValueError):
    pass


def _month(value: Any) -> date:
    if not isinstance(value, str) or not MONTH_RE.match(value):
        raise ToolInputError("month must be YYYY-MM")
    y, m = value.split("-")
    return date(int(y), int(m), 1)


def _day(value: Any, field: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ToolInputError(f"{field} must be YYYY-MM-DD") from None


def _s(value: Decimal) -> str:
    return str(money(value))


class ChatTools:
    """Tool implementations, all scoped to one user."""

    def __init__(self, db: Session, user: User) -> None:
        self.db, self.user = db, user

    def get_month_summary(self, args: dict[str, Any]) -> tuple[dict, str]:
        m = _month(args.get("month"))
        t = month_totals(self.db, self.user.id, m)
        data = {
            "month": format_month(m),
            "income": _s(t.income),
            "expense": _s(t.expense),
            "net": _s(t.net),
            "savings_rate_percent": str(t.savings_rate),
            "transaction_count": t.transaction_count,
            "expense_by_category": [
                {"category": c.name, "amount": _s(c.amount), "percent": str(c.percent)}
                for c in category_breakdown(self.db, self.user.id, m, TransactionType.EXPENSE)
            ],
            "income_by_category": [
                {"category": c.name, "amount": _s(c.amount), "percent": str(c.percent)}
                for c in category_breakdown(self.db, self.user.id, m, TransactionType.INCOME)
            ],
        }
        return data, f"Month summary for {m:%B %Y}"

    def search_transactions(self, args: dict[str, Any]) -> tuple[dict, str]:
        start = _day(args.get("start_date"), "start_date")
        end = _day(args.get("end_date"), "end_date")
        if start > end:
            raise ToolInputError("start_date must be on or before end_date")
        conditions = [
            Transaction.user_id == self.user.id,
            Transaction.transaction_date >= start,
            Transaction.transaction_date <= end,
        ]
        filters = [f"{start:%d %b %Y} to {end:%d %b %Y}"]

        ttype = args.get("transaction_type")
        if ttype is not None:
            if ttype not in ("income", "expense"):
                raise ToolInputError("transaction_type must be income or expense")
            conditions.append(Transaction.transaction_type == ttype)
            filters.append(ttype)

        category_name = args.get("category")
        if category_name:
            cats = self.db.scalars(
                select(Category.id).where(
                    accessible_categories_filter(self.user.id),
                    func.lower(Category.name) == str(category_name).strip().lower(),
                )
            ).all()
            if not cats:
                raise ToolInputError(f"No category named '{category_name}'")
            conditions.append(Transaction.category_id.in_(cats))
            filters.append(f"category {category_name}")

        tag_name = args.get("tag")
        if tag_name:
            from app.models.tag import transaction_tags
            from app.services.tag_service import find_tag_by_name

            tag = find_tag_by_name(self.db, self.user.id, str(tag_name))
            if tag is None:
                raise ToolInputError(f"No tag named '{tag_name}'")
            conditions.append(Transaction.id.in_(
                select(transaction_tags.c.transaction_id).where(transaction_tags.c.tag_id == tag.id)))
            filters.append(f"tag {tag.name}")

        text = args.get("text")
        if text:
            escaped = str(text).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            conditions.append(
                Transaction.description.ilike(pattern, escape="\\") | Transaction.notes.ilike(pattern, escape="\\")
            )
            filters.append(f'text "{text}"')

        limit = args.get("limit") or 20
        if not isinstance(limit, int) or not 1 <= limit <= MAX_TX_RESULTS:
            raise ToolInputError(f"limit must be between 1 and {MAX_TX_RESULTS}")

        totals = {"income": ZERO, "expense": ZERO}
        count = 0
        for tt, total, n in self.db.execute(
            select(Transaction.transaction_type, func.sum(Transaction.amount), func.count(Transaction.id))
            .where(*conditions)
            .group_by(Transaction.transaction_type)
        ).all():
            totals[tt] = money(total)
            count += n
        rows = self.db.scalars(
            select(Transaction).where(*conditions).order_by(Transaction.amount.desc(), Transaction.transaction_date).limit(limit)
        ).all()
        data = {
            "matching_count": count,
            "total_income": _s(totals["income"]),
            "total_expense": _s(totals["expense"]),
            "shown": len(rows),
            "transactions": [
                {
                    "date": tx.transaction_date.isoformat(),
                    "description": tx.description,
                    "amount": _s(tx.amount),
                    "type": tx.transaction_type,
                    "category": tx.category.name,
                    "payment_method": tx.payment_method,
                    "tags": [t.name for t in tx.tags],
                }
                for tx in rows
            ],
        }
        return data, "Transactions: " + ", ".join(filters)

    def get_budgets(self, args: dict[str, Any]) -> tuple[dict, str]:
        m = _month(args.get("month"))
        budgets = list_budgets_with_status(self.db, self.user.id, m)
        data = {
            "month": format_month(m),
            "budgets": [
                {
                    "category": b.category.name,
                    "limit": _s(b.amount),
                    "spent": _s(b.spent),
                    "remaining": _s(b.remaining),
                    "percent_used": str(b.percent_used),
                    "status": {"ok": "on track", "warning": "near limit", "exceeded": "over budget"}[b.status],
                }
                for b in budgets
            ],
        }
        return data, f"Budgets for {m:%B %Y}"

    def get_savings_goals(self, args: dict[str, Any]) -> tuple[dict, str]:
        goals = [goal_to_read(g) for g in self.db.scalars(
            select(SavingsGoal).where(SavingsGoal.user_id == self.user.id).order_by(SavingsGoal.name)
        ).all()]
        data = {
            "goals": [
                {
                    "name": g.name,
                    "target": _s(g.target_amount),
                    "saved": _s(g.current_amount),
                    "remaining": _s(g.remaining_amount),
                    "progress_percent": str(g.progress_percent),
                    "target_date": g.target_date.isoformat() if g.target_date else None,
                    "monthly_needed": _s(g.monthly_required) if g.monthly_required is not None else None,
                    "status": g.status,
                }
                for g in goals
            ]
        }
        return data, "Savings goals"

    def get_monthly_trend(self, args: dict[str, Any]) -> tuple[dict, str]:
        end = _month(args.get("end_month"))
        months = args.get("months") or 6
        if not isinstance(months, int) or not 1 <= months <= 12:
            raise ToolInputError("months must be between 1 and 12")
        points = monthly_trend(self.db, self.user.id, end, months)
        data = {"months": [{"month": p.month, "income": _s(p.income), "expense": _s(p.expense), "net": _s(p.net)} for p in points]}
        start = add_months(end, -(months - 1))
        return data, f"Monthly trend {start:%b %Y} to {end:%b %Y}"

    def run(self, name: str, args: Any) -> tuple[str, str | None, bool]:
        """Return (result_json, summary_or_None, is_error)."""
        handlers: dict[str, Callable[[dict[str, Any]], tuple[dict, str]]] = {
            "get_month_summary": self.get_month_summary,
            "search_transactions": self.search_transactions,
            "get_budgets": self.get_budgets,
            "get_savings_goals": self.get_savings_goals,
            "get_monthly_trend": self.get_monthly_trend,
        }
        handler = handlers.get(name)
        if handler is None:
            return f"Error: unknown tool '{name}'", None, True
        if not isinstance(args, dict):
            return "Error: tool input must be an object", None, True
        try:
            data, summary = handler(args)
        except ToolInputError as exc:
            return f"Error: {exc}", None, True
        return json.dumps(data), summary, False


def chat(db: Session, user: User, messages: list[ChatMessage], today: date | None = None) -> ChatResponse:
    """Answer a chat message, cheapest way first:

    1. A simple single command ("add 450 swiggy yesterday") -> an instant proposal card, by rules.
    2. AI_ASSISTANT_MODE=agent and a question the built-in assistant can't handle -> the LLM agent.
    3. Otherwise, or if the agent fails -> the built-in assistant.
    """
    from app.services.ai.actions import (
        budget_missing_category,
        goal_clarification,
        goal_deposits,
        quick_action,
    )
    from app.services.ai.agent import try_agent
    from app.services.ai.edit_actions import edit_or_delete
    from app.services.ml.assistant import answer_question

    if not messages or messages[-1].role != "user":
        raise ValueError("The last message must be from you.")
    if (sms := _bank_sms_reply(db, user, messages[-1].content, today)) is not None:
        return sms
    if (fix := edit_or_delete(db, user, messages[-1].content, today)) is not None:
        if isinstance(fix, str):
            return ChatResponse(reply=fix, data_used=[])
        cards, reply = fix
        return ChatResponse(reply=reply, data_used=[], actions=cards)
    if (deposits := goal_deposits(db, user, messages[-1].content, today)) is not None:
        return ChatResponse(
            reply=f"Here's what I'll add to {len(deposits)} savings goals. Check the amounts, then press Confirm "
                  "(or Confirm all). Nothing is saved until you do.",
            data_used=[],
            actions=deposits,
        )
    action = quick_action(db, user, messages[-1].content, today)
    if action is not None:
        return ChatResponse(
            reply="Here's what I'll save. Check the details, then press Confirm. Nothing is saved until you do.",
            data_used=[],
            actions=[action],
        )
    if (question := budget_missing_category(messages[-1].content)) is not None:
        return ChatResponse(reply=question, data_used=[])
    if (question := goal_clarification(db, user, messages[-1].content, today)) is not None:
        return ChatResponse(reply=question, data_used=[])
    answer = try_agent(db, user, messages, today)
    if answer is not None:
        return answer
    return answer_question(db, user, messages[-1].content, today)


def _bank_sms_reply(db: Session, user: User, text: str, today: date | None) -> ChatResponse | None:
    """Pasted bank SMS / alerts -> one card per transaction (rules only, instant)."""
    from app.services.sms_parser import looks_like_bank_sms, parse_bank_messages
    from app.services.statement_import import rows_to_actions

    if not looks_like_bank_sms(text):
        return None
    rows, ignored = parse_bank_messages(text, today)
    if not rows:
        return ChatResponse(
            reply="That doesn't look like a completed transaction (for example an OTP, a payment request or a "
                  "bill reminder), so there's nothing to add.",
            data_used=[],
        )
    result = rows_to_actions(db, user, rows, "From bank SMS", today=today)
    n = len(result.actions)
    parts = []
    if n:
        parts.append(f"Found {n} transaction{'s' if n != 1 else ''} in your message{'s' if len(rows) > 1 else ''}. "
                     "Check the details, then press Confirm. Nothing is saved until you do.")
    if result.duplicates:
        d = len(result.duplicates)
        parts.append(f"{d} {'is' if d == 1 else 'are'} already in SpendWise, so I skipped {'it' if d == 1 else 'them'}.")
    if ignored:
        parts.append(f"{ignored} message{'s' if ignored != 1 else ''} weren't completed transactions (OTP, request or reminder) and were ignored.")
    if result.unreadable:
        parts.append(f"{result.unreadable} couldn't be read.")
    return ChatResponse(reply=" ".join(parts), data_used=[], actions=result.actions)
