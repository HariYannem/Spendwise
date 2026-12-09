"""Fix and undo from the Assistant: change or delete a transaction that's already saved.

    "delete the last transaction"            "undo that"
    "remove the swiggy expense from yesterday"
    "change the swiggy one to 500"           "move yesterday's uber to travel"
    "change last transaction date to 5 dec"  "rename the last expense to Lunch with team"

Rules only: instant and free. Like every assistant change, it's a card. Nothing changes until the
user presses Confirm, the save goes through the normal PATCH/DELETE endpoints (with their ownership
checks), and each card carries an undo step for the page's Undo button.
"""

from __future__ import annotations

import re
import uuid
from datetime import date, timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, joinedload

from app.models.category import Category
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.ai import ProposedAction, UndoStep
from app.services.ai.actions import _amount, _fmt, find_category
from app.services.ai.chat import ToolInputError
from app.services.statement_import import parse_date
from app.utils.money import money

_DELETE = re.compile(r"^\s*(?:please\s+)?(?:delete|remove|erase|undo)\b", re.I)
_EDIT = re.compile(r"^\s*(?:please\s+)?(?:change|edit|update|fix|correct|move|rename|recategori[sz]e)\b", re.I)
_SPLIT = re.compile(r"\s+(?:to|into|as|should\s+be|=)\s+", re.I)
_SKIP = re.compile(r"\b(?:budgets?|goals?)\b|\?\s*$", re.I)  # budgets and goals have their own commands
_Q = re.compile(r"^\s*(how|what|when|where|which|who|why|did|do|does|can|could|should|is|are|will)\b", re.I)

_FIELDS = (
    ("amount", re.compile(r"\b(?:amount|price|cost|value)\b", re.I)),
    ("category_id", re.compile(r"\bcategor(?:y|ies|ise|ize)\b|\bmove\b|\brecategori[sz]e\b", re.I)),
    ("transaction_date", re.compile(r"\b(?:date|day)\b", re.I)),
    ("description", re.compile(r"\b(?:description|name|title|rename)\b", re.I)),
)
_FILLER = frozenset(
    "the my a an last latest recent previous most one ones transaction transactions expense expenses income "
    "entry entries payment payments record amount price cost value category date day description name title "
    "of for from on in it that this which i made added just s please delete remove erase undo change edit "
    "update fix correct move rename recategorise recategorize yesterday today".split())
_MONTH_NAMES = re.compile(r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b", re.I)
_WORD = re.compile(r"[a-z][a-z&']+", re.I)
MAX_MATCHES = 3


def _day(text: str, today: date) -> date | None:
    """yesterday / today / 2026-12-05 / 5 dec / dec 5 / 05/12/2026."""
    t = text.strip().lower().strip(" .,!'s")
    if re.search(r"\byesterday\b", t):
        return today - timedelta(days=1)
    if re.search(r"\btoday\b", t):
        return today
    m = re.search(r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b", t)
    if m:
        return parse_date(m.group(0))
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+((?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*)\b"
                  r"|\b((?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*)\s+(\d{1,2})(?:st|nd|rd|th)?\b", t)
    if m:
        d, mon = (m.group(1), m.group(2)) if m.group(1) else (m.group(4), m.group(3))
        found = parse_date(f"{int(d)} {mon[:3].title()} {today.year}")
        if found and found > today:
            found = found.replace(year=today.year - 1)
        return found
    return None


def _find(db: Session, user: User, target: str, today: date) -> list[Transaction]:
    """Transactions the user means. Words match the description or category; "last"/"it" or no words
    means the one saved most recently."""
    day = _day(target, today)
    ttype = "income" if re.search(r"\bincome\b", target, re.I) else ("expense" if re.search(r"\bexpenses?\b", target, re.I) else None)
    cleaned = _MONTH_NAMES.sub(" ", re.sub(r"\d", " ", re.sub(r"['’]s\b", " ", target)))
    words = [w.lower().strip("'") for w in _WORD.findall(cleaned)]
    words = [w for w in words if w not in _FILLER and len(w) >= 3]

    query = (select(Transaction).join(Category, Transaction.category_id == Category.id)
             .options(joinedload(Transaction.category)).where(Transaction.user_id == user.id))
    if day:
        query = query.where(Transaction.transaction_date == day)
    if ttype:
        query = query.where(Transaction.transaction_type == ttype)
    if not words:
        order = (Transaction.created_at.desc(),)
        return list(db.scalars(query.order_by(*order).limit(MAX_MATCHES if day else 1)).unique())

    query = query.where(Transaction.transaction_date >= today - timedelta(days=180))
    query = query.where(or_(*[Transaction.description.ilike(f"%{w}%") for w in words],
                            *[Category.name.ilike(f"%{w}%") for w in words]))
    rows = list(db.scalars(query.order_by(Transaction.transaction_date.desc(), Transaction.created_at.desc())
                           .limit(50)).unique())

    def score(tx: Transaction) -> tuple[int, int]:
        desc, cat = tx.description.lower(), tx.category.name.lower()
        return sum(w in desc for w in words), sum(w in cat for w in words)

    if not rows:
        return []
    best = max(score(t) for t in rows)
    return [t for t in rows if score(t) == best][:MAX_MATCHES]


def _summary(user: User, tx: Transaction) -> list[str]:
    return [f"{_fmt(user, tx.amount)} · {tx.description}", f"{tx.category.name} · {tx.transaction_date:%d %b %Y}"]


def _delete_card(user: User, tx: Transaction) -> ProposedAction:
    original = {"category_id": str(tx.category_id), "description": tx.description, "amount": str(money(tx.amount)),
                "transaction_type": tx.transaction_type, "transaction_date": tx.transaction_date.isoformat(),
                "payment_method": tx.payment_method}
    if tx.notes:
        original["notes"] = tx.notes
    return ProposedAction(
        kind="delete_transaction", title=f"Delete {tx.transaction_type}", details=_summary(user, tx),
        method="DELETE", path=f"/transactions/{tx.id}",
        undo=UndoStep(method="POST", path="/transactions", body=original, idempotency_key=str(uuid.uuid4())),
    )


def _edit_card(db: Session, user: User, tx: Transaction, field: str, change: str, today: date) -> ProposedAction:
    if field == "amount":
        amounts = re.findall(r"\d[\d,]*(?:\.\d+)?", change)
        if len(amounts) != 1:
            raise ToolInputError("Give one new amount, e.g. \"change it to 500\".")
        value = str(_amount(amounts[0].replace(",", "")) * (1000 if re.search(r"\d\s*k\b", change, re.I) else 1))
        old, label = str(money(tx.amount)), (_fmt(user, tx.amount), _fmt(user, money(value)))
        name = "Amount"
    elif field == "transaction_date":
        new_day = _day(change, today)
        if new_day is None:
            raise ToolInputError("Give the new date, e.g. \"yesterday\", \"5 Dec\" or \"2026-12-05\".")
        value, old = new_day.isoformat(), tx.transaction_date.isoformat()
        label, name = (f"{tx.transaction_date:%d %b %Y}", f"{new_day:%d %b %Y}"), "Date"
    elif field == "description":
        value = " ".join(change.split()).strip(" .!\"'")[:255]
        if not value:
            raise ToolInputError("Give the new description.")
        old, label, name = tx.description, (tx.description, value), "Description"
    else:
        category = find_category(db, user.id, change.strip(" .!"), tx.transaction_type)
        value, old = str(category.id), str(tx.category_id)
        label, name = (tx.category.name, category.name), "Category"
    if value == old:
        raise ToolInputError(f"{name} is already {label[1]}.")
    return ProposedAction(
        kind="edit_transaction", title=f"Change {tx.transaction_type}",
        details=[_summary(user, tx)[0] + f" · {tx.transaction_date:%d %b %Y}", f"{name}: {label[0]} → {label[1]}"],
        method="PATCH", path=f"/transactions/{tx.id}", body={field: value},
        undo=UndoStep(method="PATCH", path=f"/transactions/{tx.id}", body={field: old}),
    )


def _field_for(target: str, change: str, verb_text: str) -> str:
    for name, pattern in _FIELDS:
        if pattern.search(target) or pattern.search(verb_text):
            return name
    if _day(change, date.today()) and not re.fullmatch(r"\s*(?:rs\.?|inr|₹)?\s*\d[\d,]*(?:\.\d+)?\s*k?\s*(?:/-)?\s*", change, re.I):
        return "transaction_date"
    if re.fullmatch(r"\s*(?:rs\.?|inr|₹)?\s*\d[\d,]*(?:\.\d+)?\s*k?\s*(?:/-)?\s*(?:rupees|rs)?\s*[.!]?\s*", change, re.I):
        return "amount"
    return "category_id"


def edit_or_delete(db: Session, user: User, text: str, today: date | None = None) -> tuple[list[ProposedAction], str] | str | None:
    """(cards, reply) for a fix/undo command, a short explanation when it can't be done, or None
    when the message isn't one."""
    today = today or date.today()
    if _Q.search(text) or _SKIP.search(text):
        return None
    deleting = bool(_DELETE.search(text))
    if not deleting and not _EDIT.search(text):
        return None
    verb = (_DELETE if deleting else _EDIT).search(text).group(0)
    rest = text[len(verb):].strip()
    if re.search(r"\b(?:all|every|everything|account)\b", rest, re.I):
        return None  # never bulk changes from chat; one transaction at a time

    if deleting:
        matches = _find(db, user, rest, today)
        if not matches:
            return f"I couldn't find a transaction matching \"{rest}\" in the last 6 months. Check the Transactions page."
        cards = [_delete_card(user, tx) for tx in matches]
    else:
        parts = _SPLIT.split(rest, maxsplit=1)
        if len(parts) != 2 or not parts[1].strip():
            return ("Tell me what to change it to, for example: \"change the Swiggy one to 500\", "
                    "\"move yesterday's Uber to Travel\" or \"change the last transaction date to 5 Dec\".")
        target, change = parts
        field = _field_for(target, change, verb)
        matches = _find(db, user, target, today)
        if not matches:
            return f"I couldn't find a transaction matching \"{target}\" in the last 6 months. Check the Transactions page."
        cards, problems = [], []
        for tx in matches:
            try:
                cards.append(_edit_card(db, user, tx, field, change, today))
            except ToolInputError as exc:
                problems.append(str(exc))
        if not cards:
            return problems[0]

    if len(cards) == 1:
        reply = "Here's the change. Check it, then press Confirm. Nothing changes until you do."
    else:
        reply = (f"I found {len(cards)} transactions that match. Confirm the one you mean and cancel the others. "
                 "Nothing changes until you confirm.")
    return cards, reply
