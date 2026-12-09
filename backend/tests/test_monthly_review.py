"""Monthly review email: figures from code, sent once per user per month, optional AI opening."""

from datetime import date

import pytest

import app.services.monthly_review as monthly_review
from app.core.config import settings
from app.services.ai.providers.base import ChatStep
from app.services.email import EmailError

NOV = date(2026, 11, 1)
DEC_2 = date(2026, 12, 2)  # the scheduler runs early in December and reviews November


@pytest.fixture
def november(client, auth_headers, categories, create_tx):
    """A user with spending in August-November, a November budget and a goal."""
    food, shop, salary = (categories[n]["id"] for n in ("Food & Dining", "Shopping", "Salary"))
    for m in ("2026-08", "2026-09", "2026-10"):
        create_tx(auth_headers, food, amount="3000.00", description="Groceries", transaction_date=f"{m}-10")
        create_tx(auth_headers, shop, amount="1000.00", description="Clothes", transaction_date=f"{m}-12")
    create_tx(auth_headers, food, amount="3500.00", description="Groceries", transaction_date="2026-11-10")
    create_tx(auth_headers, shop, amount="9000.00", description="New phone", transaction_date="2026-11-20")
    create_tx(auth_headers, salary, amount="50000.00", description="Salary", transaction_type="income",
              transaction_date="2026-11-01")
    client.post("/api/budgets", json={"category_id": shop, "month": "2026-11", "amount": "2000.00"}, headers=auth_headers)
    client.post("/api/goals", json={"name": "Goa trip", "target_amount": "40000.00"}, headers=auth_headers)
    return auth_headers


def reviews(outbox):
    """Only the monthly review emails (the setup also triggers a budget alert)."""
    return [e for e in outbox if "review" in e["subject"]]


def preview(client, headers, month="2026-11"):
    resp = client.get("/api/reports/monthly-review", params={"month": month}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_review_content_comes_from_the_data(client, november):
    r = preview(client, november)
    body = r["body"]
    assert r["subject"] == "Your SpendWise review for November 2026" and not r["empty"]
    assert "Income:      INR 50,000.00" in body and "Spent:       INR 12,500.00" in body
    assert "Saved:       INR 37,500.00 (75.0% of income)" in body
    assert "212% more spending than the month before" in body          # 12,500 vs 4,000
    assert "- Shopping: INR 9,000.00 (72.0%)" in body                  # top category
    assert "Higher than usual:\n  - Shopping: INR 9,000.00, usually about INR 1,000.00 a month" in body
    assert "Shopping: over by INR 7,000.00" in body                    # budget 2,000
    assert "Goa trip: 0.0% saved" in body
    assert "Biggest expense: New phone, INR 9,000.00 on 20 Nov." in body
    assert "turn off the monthly review" in body


def test_empty_month_is_not_worth_an_email(client, auth_headers):
    assert preview(client, auth_headers, "2026-11")["empty"] is True


def test_scheduler_sends_each_user_once(november, sent_emails):
    assert monthly_review.send_due_reviews(today=DEC_2) == 1
    assert reviews(sent_emails)[-1]["to"] == "alice@example.com"
    assert reviews(sent_emails)[-1]["subject"] == "Your SpendWise review for November 2026"
    assert monthly_review.send_due_reviews(today=DEC_2) == 0          # already sent
    assert monthly_review.send_due_reviews(today=date(2026, 12, 3)) == 0
    assert len(reviews(sent_emails)) == 1


def test_not_sent_late_in_the_month(november, sent_emails):
    assert monthly_review.send_due_reviews(today=date(2026, 12, 20)) == 0
    assert reviews(sent_emails) == []


def test_users_who_switched_it_off_or_had_no_activity_are_skipped(client, november, register_user, sent_emails):
    register_user(email="quiet@example.com")                       # no transactions
    client.patch("/api/auth/me", json={"monthly_review": False}, headers=november)
    assert monthly_review.send_due_reviews(today=DEC_2) == 0
    assert reviews(sent_emails) == []


def test_failed_email_is_retried_next_run(november, monkeypatch, sent_emails):
    def broken(to, subject, body):
        raise EmailError("SMTP down")

    monkeypatch.setattr(monthly_review, "send_email", broken)
    assert monthly_review.send_due_reviews(today=DEC_2) == 0
    monkeypatch.setattr(monthly_review, "send_email",
                        lambda to, subject, body: sent_emails.append({"to": to, "subject": subject, "body": body}))
    assert monthly_review.send_due_reviews(today=DEC_2) == 1


def test_send_now_endpoint(client, november):
    resp = client.post("/api/reports/monthly-review/send", params={"month": "2026-11"}, headers=november)
    assert resp.status_code == 202 and "alice@example.com" in resp.json()["detail"]


@pytest.fixture
def ai_on(monkeypatch, fake_ai):
    from app.services.ai import client as ai_client

    monkeypatch.setattr(settings, "monthly_review_ai_summary", True)
    monkeypatch.setattr(ai_client, "get_agent_provider", lambda: fake_ai)
    return fake_ai


def test_ai_opening_is_used_when_its_figures_are_real(november, ai_on, sent_emails):
    ai_on.steps = [ChatStep(text="November was a big month: you spent 12500.00, mostly on a new phone. "
                                 "You still kept 75.0% of your income.")]
    monthly_review.send_due_reviews(today=DEC_2)
    assert "November was a big month" in reviews(sent_emails)[-1]["body"]


def test_ai_opening_with_invented_figures_is_dropped(november, ai_on, sent_emails):
    ai_on.steps = [ChatStep(text="You spent 99,999.00 in November!")]
    monthly_review.send_due_reviews(today=DEC_2)
    body = reviews(sent_emails)[-1]["body"]
    assert "99,999" not in body and "Here's how November 2026 went." in body
