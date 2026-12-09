"""Regular payments (rent, subscriptions, bills): find them, remind before they're due, spot price rises.

A payment counts as regular when the same merchant appears in at least 3 different months of the
last 6 (2 for the Subscriptions category), with similar amounts (within 25% of the usual) on
similar days of the month (within 6 days). Its next due date is that usual day in the month after
the last payment. Plain rules, no AI model.

- ``send_bill_reminders`` (daily, from the scheduler): one email listing the regular payments due in
  the next 3 days, each bill reminded once per due date.
- ``price_increase`` (after each new expense): "Netflix went up from INR 649.00 to INR 799.00".
"""

from __future__ import annotations

import logging
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from statistics import median

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.category import Category
from app.models.enums import TransactionType
from app.models.notification import NotificationSent
from app.models.transaction import Transaction
from app.models.user import User
from app.services.email import EmailError, send_email
from app.services.notify import FOOTER_REMINDERS
from app.services.statement_import import clean_narration
from app.utils.dates import add_months, days_in_month, first_day_of_month
from app.utils.money import money

logger = logging.getLogger(__name__)

REMIND_DAYS_AHEAD = 3
AMOUNT_TOLERANCE = Decimal("0.25")
DAY_SPREAD = 6


def merchant_key(description: str) -> str:
    """'Netflix subscription' / 'NETFLIX.COM' / 'Netflix' -> 'netflix'."""
    cleaned = clean_narration(description or "").lower().split()
    return cleaned[0].strip(".'") if cleaned else ""


@dataclass
class Series:
    key: str
    name: str
    category: str
    typical: Decimal       # usual monthly amount (before the latest payment)
    last_amount: Decimal
    usual_day: int
    last_date: date
    next_due: date
    months: int


def detect_recurring(db: Session, user_id: uuid.UUID, today: date, exclude_id: uuid.UUID | None = None) -> list[Series]:
    start = add_months(first_day_of_month(today), -5)
    query = (select(Transaction.id, Transaction.transaction_date, Transaction.amount, Transaction.description, Category.name)
             .join(Category, Transaction.category_id == Category.id)
             .where(Transaction.user_id == user_id, Transaction.transaction_type == TransactionType.EXPENSE.value,
                    Transaction.transaction_date >= start, Transaction.transaction_date <= today))
    by_key: dict[str, list] = defaultdict(list)
    for tx_id, d, amount, desc, cat in db.execute(query).all():
        if tx_id == exclude_id:
            continue
        key = merchant_key(desc)
        if key:
            by_key[key].append((d, money(amount), desc, cat))

    result = []
    for key, items in by_key.items():
        per_month: dict[tuple[int, int], list] = defaultdict(list)
        for d, amount, desc, cat in items:
            per_month[(d.year, d.month)].append((d, amount, desc, cat))
        category = items[-1][3]
        if len(per_month) < (2 if category == "Subscriptions" else 3):
            continue
        months = sorted(per_month)
        if sum(1 for m in months if len(per_month[m]) == 1) < len(months) - 1:
            continue  # several payments a month (e.g. food orders): not a monthly bill
        monthly =[sum((a for _, a, _, _ in per_month[m]), Decimal(0)) for m in months]
        days = [max(d for d, _, _, _ in per_month[m]).day for m in months]
        typical_all = Decimal(str(median(monthly)))
        if any(abs(a - typical_all) > typical_all * AMOUNT_TOLERANCE for a in monthly[:-1]):
            continue  # amounts too different to be the same bill
        if max(days) - min(days) > DAY_SPREAD:
            continue
        last_date = max(d for d, _, _, _ in items)
        usual_day = int(median(days))
        due_month = add_months(first_day_of_month(last_date), 1)
        next_due = due_month.replace(day=min(usual_day, days_in_month(due_month)))
        previous = monthly[:-1] or monthly
        result.append(Series(
            key=key, name=clean_narration(items[-1][2]), category=category,
            typical=money(Decimal(str(median(previous)))), last_amount=money(monthly[-1]),
            usual_day=usual_day, last_date=last_date, next_due=next_due, months=len(months),
        ))
    return sorted(result, key=lambda s: s.next_due)


# --- bill reminders (daily) ---------------------------------------------------------------


def send_bill_reminders(today: date | None = None) -> int:
    """Email each user the regular payments due in the next few days. Returns emails sent."""
    today = today or date.today()
    with SessionLocal() as db:
        users = db.scalars(select(User.id).where(User.is_active.is_(True), User.bill_reminders.is_(True))).all()
    sent = 0
    for user_id in users:
        try:
            sent += _remind_user(user_id, today)
        except Exception:
            logger.exception("Bill reminders for %s failed", user_id)
    return sent


def _remind_user(user_id: uuid.UUID, today: date) -> int:
    with SessionLocal() as db:
        user = db.get(User, user_id)
        due = [s for s in detect_recurring(db, user_id, today)
               if today <= s.next_due <= today + timedelta(days=REMIND_DAYS_AHEAD)]
        new: list[tuple[Series, uuid.UUID]] = []
        for s in due:  # record each bill+due date once; already-reminded ones are skipped
            record = NotificationSent(user_id=user_id, kind="bill_reminder", key=f"{s.key}|{s.next_due}")
            try:
                with db.begin_nested():
                    db.add(record)
                new.append((s, record.id))
            except IntegrityError:
                continue
        db.commit()
        if not new:
            return 0
        subject, body = _reminder_email(user, [s for s, _ in new], today)
        to = user.email
    try:
        send_email(to, subject, body)
    except EmailError as exc:
        logger.warning("Bill reminder not sent: %s", exc)
        with SessionLocal() as db:
            for _, rid in new:
                db.query(NotificationSent).filter(NotificationSent.id == rid).delete()
            db.commit()
        return 0
    return 1


def _reminder_email(user: User, bills: list[Series], today: date) -> tuple[str, str]:
    cur = user.preferred_currency

    def when(d: date) -> str:
        return "today" if d == today else "tomorrow" if d == today + timedelta(days=1) else f"on {d:%a %d %b}"

    if len(bills) == 1:
        b = bills[0]
        subject = f"SpendWise: {b.name} (about {cur} {b.typical:,.2f}) is due {when(b.next_due)}"
    else:
        subject = f"SpendWise: {len(bills)} regular payments due in the next few days"
    lines = [f"Hi {user.name},", "", "These regular payments are coming up:", ""]
    for b in bills:
        lines.append(f"  - {b.name}: about {cur} {b.typical:,.2f}, due {when(b.next_due)} ({b.category})")
    lines += ["", "Dates are based on when you usually pay; amounts on what you usually pay.",
              f"See your transactions: {settings.app_url.rstrip('/')}/transactions", "", FOOTER_REMINDERS]
    return subject, "\n".join(lines)


# --- price increase (after a new expense) --------------------------------------------------

PRICE_RISE_MIN_PERCENT = Decimal("5")
PRICE_RISE_MIN_AMOUNT = Decimal("10")


def price_increase(db: Session, user_id: uuid.UUID, tx: Transaction) -> Series | None:
    """The regular payment this expense belongs to, if it now costs noticeably more than usual."""
    key = merchant_key(tx.description)
    series = next((s for s in detect_recurring(db, user_id, tx.transaction_date, exclude_id=tx.id) if s.key == key), None)
    if series is None:
        return None
    amount, before = money(tx.amount), series.last_amount  # compare with the latest price paid
    if amount - before >= PRICE_RISE_MIN_AMOUNT and amount >= before * (1 + PRICE_RISE_MIN_PERCENT / 100):
        return series
    return None
