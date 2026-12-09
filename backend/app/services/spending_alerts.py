"""Spending alerts after a new expense is saved (background task, rules only):

- Unusual amount: much more than usual for that merchant (3x its usual and at least 500 more), or,
  without merchant history, for that category (4x and at least 2,000 more).
- Possible duplicate: the same amount at the same merchant on the same day, added within 24 hours.
- Price increase: a regular payment (subscription, bill) that now costs more than last time.

Only expenses dated in the last 7 days are checked, so importing an old statement doesn't send a
flood of emails. Each alert is sent once (see notify.notify_once) and respects the user's
"Budget & spending alerts" switch.
"""

from __future__ import annotations

import logging
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from statistics import median

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.enums import TransactionType
from app.models.transaction import Transaction
from app.models.user import User
from app.services.alert_context import ai_tip, category_context
from app.services.notify import FOOTER_ALERTS, already_sent, notify_once
from app.services.recurring import merchant_key, price_increase
from app.utils.money import money

logger = logging.getLogger(__name__)

RECENT_DAYS = 7
MERCHANT_FACTOR, MERCHANT_MIN_EXTRA, MERCHANT_MIN_HISTORY = Decimal(3), Decimal(500), 3
CATEGORY_FACTOR, CATEGORY_MIN_EXTRA, CATEGORY_MIN_HISTORY = Decimal(4), Decimal(2000), 5


def check_new_expense(tx_id: uuid.UUID, today: date | None = None) -> None:
    """Background task: run every spending check for one newly saved expense."""
    today = today or date.today()
    try:
        with SessionLocal() as db:
            tx = db.get(Transaction, tx_id)
            if tx is None or tx.transaction_type != TransactionType.EXPENSE.value:
                return
            if tx.transaction_date < today - timedelta(days=RECENT_DAYS) or tx.transaction_date > today:
                return
            snapshot = (tx.user_id, tx.id, tx.description, money(tx.amount), tx.transaction_date)
            unusual = _unusual(db, tx)
            duplicate = _duplicate_of(db, tx)
            rise = price_increase(db, tx.user_id, tx)
            rise_info = (rise.name, rise.last_amount) if rise else None
    except Exception:
        logger.exception("Spending check failed")
        return

    user_id, tid, desc, amount, when = snapshot
    if unusual and not already_sent(user_id, "unusual_amount", str(tid)):
        job = threading.Thread(target=_explain_and_send_unusual, args=(user_id, tid, desc, amount, when, *unusual),
                               daemon=True)
        if settings.alert_ai_summary:
            job.start()  # the AI tip can take a while on a laptop: don't hold a request slot for it
        else:
            job.run()
    if duplicate is not None:
        key = "|".join(sorted([str(tid), str(duplicate)]))
        notify_once(user_id, "possible_duplicate", key, "email_alerts", lambda db, u: _email(
            u, f"SpendWise: possible duplicate charge, {desc}",
            [f"Two payments of {_fmt(u, amount)} to {desc} on {when:%d %b} were added.",
             "If both are right, ignore this. If one is a mistake or a double charge, delete it on the "
             "Transactions page (and check with your bank if you were charged twice)."]))
    if rise_info:
        name, before = rise_info
        extra = amount - before
        notify_once(user_id, "price_increase", str(tid), "email_alerts", lambda db, u: _email(
            u, f"SpendWise: {name} went up to {_fmt(u, amount)}",
            [f"Your regular payment to {name} went up from {_fmt(u, before)} to {_fmt(u, amount)} "
             f"({extra / before * 100:.0f}% more).",
             f"If you pay it monthly, that's {_fmt(u, extra)} more a month, about {_fmt(u, extra * 12)} a year.",
             "If you didn't expect this, check the plan or subscription."]))


def _explain_and_send_unusual(user_id: uuid.UUID, tid: uuid.UUID, desc: str, amount: Decimal, when: date,
                              usual: Decimal, basis: str) -> None:
    """Unusual-payment alert with context (computed) and an optional one-sentence tip (local model)."""
    try:
        with SessionLocal() as db:
            user, tx = db.get(User, user_id), db.get(Transaction, tid)
            if user is None or tx is None:
                return
            times = amount / usual if usual > 0 else None
            lead = (f"That's {times:.0f}x your usual {basis} (about {_fmt(user, usual)})."
                    if times and times >= 2 else f"That's much more than your usual {basis}, about {_fmt(user, usual)}.")
            ctx = category_context(db, user, tx.category_id, when)
            facts = {"payment": desc, "amount": str(amount), "usual": str(usual),
                     "times_usual": f"{times:.0f}" if times else None, **ctx.facts}
        tip = ai_tip(facts)  # no DB connection held while the model thinks
        lines = [f"{desc}: {_fmt(user, amount)} on {when:%d %b}.", lead, "", *ctx.lines]
        if tip:
            lines += ["", f"Tip: {tip}"]
        lines += ["", "If you made this payment, there's nothing to do."]
        notify_once(user_id, "unusual_amount", str(tid), "email_alerts",
                    lambda db, u: _email(u, f"SpendWise: unusually large payment, {desc}", lines))
    except Exception:
        logger.exception("Unusual payment alert failed")


def _fmt(user: User, value: Decimal) -> str:
    return f"{user.preferred_currency} {money(value):,.2f}"


def _email(user: User, subject: str, lines: list[str]) -> tuple[str, str]:
    body = [f"Hi {user.name},", "", *lines, "",
            f"See your transactions: {settings.app_url.rstrip('/')}/transactions", "", FOOTER_ALERTS]
    return subject, "\n".join(body)


def _history(db: Session, tx: Transaction) -> list[tuple[str, Decimal, uuid.UUID]]:
    since = tx.transaction_date - timedelta(days=365)
    rows = db.execute(select(Transaction.description, Transaction.amount, Transaction.category_id).where(
        Transaction.user_id == tx.user_id, Transaction.transaction_type == TransactionType.EXPENSE.value,
        Transaction.id != tx.id, Transaction.transaction_date >= since,
        Transaction.transaction_date <= tx.transaction_date)).all()
    return [(d, money(a), c) for d, a, c in rows]


def _unusual(db: Session, tx: Transaction) -> tuple[Decimal, str] | None:
    """(usual amount, what it's compared with) when this expense is far above usual."""
    amount = money(tx.amount)
    history = _history(db, tx)
    key = merchant_key(tx.description)
    same_merchant = [a for d, a, _ in history if merchant_key(d) == key]
    if len(same_merchant) >= MERCHANT_MIN_HISTORY:
        usual = money(Decimal(str(median(same_merchant))))
        if amount >= usual * MERCHANT_FACTOR and amount - usual >= MERCHANT_MIN_EXTRA:
            return usual, f"payment to {tx.description}"
        return None
    same_category = [a for _, a, c in history if c == tx.category_id]
    if len(same_category) >= CATEGORY_MIN_HISTORY:
        usual = money(Decimal(str(median(same_category))))
        if amount >= usual * CATEGORY_FACTOR and amount - usual >= CATEGORY_MIN_EXTRA:
            return usual, f"{tx.category.name} payment"
    return None


def _duplicate_of(db: Session, tx: Transaction) -> uuid.UUID | None:
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    key = merchant_key(tx.description)
    for other_id, desc in db.execute(select(Transaction.id, Transaction.description).where(
            Transaction.user_id == tx.user_id, Transaction.id != tx.id,
            Transaction.transaction_type == TransactionType.EXPENSE.value,
            Transaction.transaction_date == tx.transaction_date, Transaction.amount == tx.amount,
            Transaction.created_at >= since)).all():
        if merchant_key(desc) == key:
            return other_id
    return None
