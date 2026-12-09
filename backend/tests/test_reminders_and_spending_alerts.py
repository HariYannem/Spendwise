"""Bill reminders, price increases, unusual amounts and possible duplicate charges."""

from datetime import date, timedelta

import pytest

import app.services.recurring as recurring
from app.db.session import SessionLocal
from app.models.user import User
from app.services.email import EmailError
from app.utils.dates import add_months

TODAY = date.today()


def months_ago(n: int, day: int | None = None) -> str:
    first = add_months(TODAY.replace(day=1), -n)
    return first.replace(day=min(day or TODAY.day, 28)).isoformat()


def user_id(email="alice@example.com"):
    with SessionLocal() as db:
        return db.query(User.id).filter(User.email == email).scalar()


def by_subject(outbox, text):
    return [e for e in outbox if text in e["subject"]]


# --- recurring detection & bill reminders ------------------------------------------------------

@pytest.fixture
def netflix(auth_headers, categories, create_tx):
    subs = categories["Subscriptions"]["id"]
    for m in ("2026-09-10", "2026-10-10", "2026-11-10"):
        create_tx(auth_headers, subs, amount="649.00", description="Netflix", transaction_date=m)
    return auth_headers


def test_monthly_payment_is_found_with_its_next_due_date(netflix):
    with SessionLocal() as db:
        series = recurring.detect_recurring(db, user_id(), date(2026, 12, 8))
    assert [(s.key, s.typical, s.next_due) for s in series] == [("netflix", 649, date(2026, 12, 10))]


def test_irregular_spending_is_not_a_bill(auth_headers, categories, create_tx):
    food = categories["Food & Dining"]["id"]
    for d, a in (("2026-09-03", "450"), ("2026-09-20", "1200"), ("2026-10-11", "300"), ("2026-11-25", "2500")):
        create_tx(auth_headers, food, amount=a, description="Swiggy", transaction_date=d)
    with SessionLocal() as db:
        assert recurring.detect_recurring(db, user_id(), date(2026, 12, 8)) == []


def test_reminder_sent_once_per_due_date(netflix, sent_emails):
    assert recurring.send_bill_reminders(today=date(2026, 12, 8)) == 1
    mail = by_subject(sent_emails, "Netflix")[0]
    assert mail["subject"] == "SpendWise: Netflix (about INR 649.00) is due on Thu 10 Dec"
    assert "turn off bill reminders" in mail["body"]
    assert recurring.send_bill_reminders(today=date(2026, 12, 9)) == 0  # already reminded for 10 Dec
    assert recurring.send_bill_reminders(today=date(2026, 12, 3)) == 0  # not due within 3 days


def test_several_bills_in_one_email(netflix, categories, create_tx, sent_emails):
    rent = categories["Housing"]["id"]
    for m in ("2026-09-09", "2026-10-09", "2026-11-09"):
        create_tx(netflix, rent, amount="15000.00", description="Rent", transaction_date=m)
    assert recurring.send_bill_reminders(today=date(2026, 12, 8)) == 1
    mail = by_subject(sent_emails, "regular payments due")[0]
    assert "Rent: about INR 15,000.00, due tomorrow" in mail["body"] and "Netflix" in mail["body"]


def test_reminders_switch_and_retry(client, netflix, monkeypatch, sent_emails):
    client.patch("/api/auth/me", json={"bill_reminders": False}, headers=netflix)
    assert recurring.send_bill_reminders(today=date(2026, 12, 8)) == 0
    client.patch("/api/auth/me", json={"bill_reminders": True}, headers=netflix)

    def broken(to, subject, body):
        raise EmailError("SMTP down")

    monkeypatch.setattr(recurring, "send_email", broken)
    assert recurring.send_bill_reminders(today=date(2026, 12, 8)) == 0
    monkeypatch.setattr(recurring, "send_email",
                        lambda to, subject, body: sent_emails.append({"to": to, "subject": subject, "body": body}))
    assert recurring.send_bill_reminders(today=date(2026, 12, 8)) == 1  # retried after the failure


# --- alerts after a new expense (dates near today, as the checks only look at recent expenses) ----

def test_price_increase_on_a_regular_payment(auth_headers, categories, create_tx, sent_emails):
    subs = categories["Subscriptions"]["id"]
    for n in (3, 2, 1):
        create_tx(auth_headers, subs, amount="649.00", description="Netflix", transaction_date=months_ago(n))
    create_tx(auth_headers, subs, amount="799.00", description="Netflix", transaction_date=TODAY.isoformat())
    mail = by_subject(sent_emails, "went up")
    assert mail and mail[0]["subject"] == "SpendWise: Netflix went up to INR 799.00"
    assert "from INR 649.00 to INR 799.00 (23% more)" in mail[0]["body"]


def test_unusual_amount_for_a_merchant(auth_headers, categories, create_tx, sent_emails):
    food = categories["Food & Dining"]["id"]
    for n, a in ((3, "400"), (2, "450"), (1, "500")):
        create_tx(auth_headers, food, amount=a, description="Swiggy", transaction_date=months_ago(n, 5))
    create_tx(auth_headers, food, amount="400.00", description="Swiggy", transaction_date=TODAY.isoformat())
    assert by_subject(sent_emails, "unusually large") == []
    create_tx(auth_headers, food, amount="4500.00", description="Swiggy party order", transaction_date=TODAY.isoformat())
    mail = by_subject(sent_emails, "unusually large")
    assert len(mail) == 1 and "That's 11x your usual payment to Swiggy party order (about INR 425.00)." in mail[0]["body"]


def test_unusual_amount_for_a_category(auth_headers, categories, create_tx, sent_emails):
    shop = categories["Shopping"]["id"]
    for i in range(5):
        create_tx(auth_headers, shop, amount="800.00", description=f"Store {chr(65 + i)}", transaction_date=months_ago(1, i + 1))
    create_tx(auth_headers, shop, amount="9000.00", description="Croma", transaction_date=TODAY.isoformat())
    mail = by_subject(sent_emails, "unusually large")
    assert len(mail) == 1 and "That's 11x your usual Shopping payment (about INR 800.00)." in mail[0]["body"]


def test_possible_duplicate_charge(auth_headers, categories, create_tx, sent_emails):
    food = categories["Food & Dining"]["id"]
    create_tx(auth_headers, food, amount="649.00", description="Zomato", transaction_date=TODAY.isoformat())
    assert by_subject(sent_emails, "duplicate") == []
    create_tx(auth_headers, food, amount="649.00", description="ZOMATO", transaction_date=TODAY.isoformat())
    mail = by_subject(sent_emails, "duplicate")
    assert len(mail) == 1 and "If both are right, ignore this" in mail[0]["body"]


def test_old_imports_and_switched_off_users_get_no_alerts(client, auth_headers, categories, create_tx, sent_emails):
    food = categories["Food & Dining"]["id"]
    old = (TODAY - timedelta(days=60)).isoformat()
    create_tx(auth_headers, food, amount="649.00", description="Zomato", transaction_date=old)
    create_tx(auth_headers, food, amount="649.00", description="Zomato", transaction_date=old)
    assert by_subject(sent_emails, "duplicate") == []          # older than 7 days: not checked
    client.patch("/api/auth/me", json={"email_alerts": False}, headers=auth_headers)
    create_tx(auth_headers, food, amount="300.00", description="Dunzo", transaction_date=TODAY.isoformat())
    create_tx(auth_headers, food, amount="300.00", description="Dunzo", transaction_date=TODAY.isoformat())
    assert by_subject(sent_emails, "duplicate") == []          # alerts switched off
