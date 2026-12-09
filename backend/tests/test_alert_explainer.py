"""Alert explainer: unusual-payment and over-budget emails come with context, and an optional AI tip."""

from datetime import date, timedelta

import pytest

from app.core.config import settings
from app.db.session import SessionLocal
from app.models.savings_goal import SavingsGoal
from app.models.user import User
from app.services.ai.providers.base import ChatStep
from app.services.alert_context import goals_behind
from app.utils.dates import add_months

TODAY = date.today()
MONTH = TODAY.strftime("%Y-%m")


def months_ago(n: int, day: int) -> str:
    return add_months(TODAY.replace(day=1), -n).replace(day=day).isoformat()


def unusual(outbox):
    return [e for e in outbox if "unusually large" in e["subject"]]


def make_goal_behind(client, headers, name="Goa trip", target="60000.00", months=6):
    """A goal created 'months' ago with nothing saved: well behind a straight-line plan."""
    goal = client.post("/api/goals", json={"name": name, "target_amount": target,
                                           "target_date": (TODAY + timedelta(days=30 * months)).isoformat()},
                       headers=headers).json()
    with SessionLocal() as db:
        g = db.get(SavingsGoal, goal["id"])
        g.created_at = g.created_at - timedelta(days=30 * months)
        db.commit()
    return goal


@pytest.fixture
def croma(auth_headers, categories, create_tx):
    """Usual electronics spend of about 3,000, then a 12,000 payment today."""
    shop = categories["Shopping"]["id"]
    for n in (3, 2, 1):
        create_tx(auth_headers, shop, amount="3000.00", description="Croma", transaction_date=months_ago(n, 5))
    return shop


def test_unusual_payment_email_has_context(client, auth_headers, croma, create_tx, sent_emails):
    make_goal_behind(client, auth_headers)
    create_tx(auth_headers, croma, amount="12000.00", description="Croma", transaction_date=TODAY.isoformat())
    body = unusual(sent_emails)[0]["body"]
    assert "Croma: INR 12,000.00" in body
    assert "That's 4x your usual payment to Croma (about INR 3,000.00)." in body
    assert f"You don't have a Shopping budget for {TODAY:%B %Y}." in body
    assert "You've spent INR 12,000.00 on Shopping this month; a usual month is about INR 3,000.00." in body
    assert "Your Goa trip goal is INR 30,000.00 behind schedule." in body
    assert "Tip:" not in body  # AI tip is off in tests


def test_budget_line_when_there_is_a_budget(client, auth_headers, croma, create_tx, sent_emails):
    client.post("/api/budgets", json={"category_id": croma, "month": MONTH, "amount": "20000.00"}, headers=auth_headers)
    create_tx(auth_headers, croma, amount="12000.00", description="Croma", transaction_date=TODAY.isoformat())
    assert "Your Shopping budget is INR 20,000.00; INR 8,000.00 is left this month." in unusual(sent_emails)[0]["body"]


def test_over_budget_email_has_context(client, auth_headers, croma, create_tx, sent_emails):
    make_goal_behind(client, auth_headers)
    client.post("/api/budgets", json={"category_id": croma, "month": MONTH, "amount": "1000.00"}, headers=auth_headers)
    create_tx(auth_headers, croma, amount="1500.00", description="Croma", transaction_date=TODAY.isoformat())
    over = [e for e in sent_emails if "over budget" in e["subject"]][0]["body"]
    assert "a usual month is about INR 3,000.00" in over
    assert "Goa trip goal is INR 30,000.00 behind schedule" in over


def test_goals_on_track_or_done_are_not_mentioned(client, auth_headers):
    client.post("/api/goals", json={"name": "Fresh goal", "target_amount": "60000.00",  # just created
                                    "target_date": (TODAY + timedelta(days=180)).isoformat()}, headers=auth_headers)
    done = client.post("/api/goals", json={"name": "Done", "target_amount": "100.00",
                                           "target_date": (TODAY + timedelta(days=5)).isoformat()}, headers=auth_headers).json()
    client.post(f"/api/goals/{done['id']}/contribute", json={"amount": "100.00"}, headers=auth_headers)
    with SessionLocal() as db:
        uid = db.query(User.id).filter(User.email == "alice@example.com").scalar()
        assert goals_behind(db, uid, TODAY) == []


@pytest.fixture
def ai_tip_on(monkeypatch, fake_ai):
    from app.services.ai import client as ai_client

    monkeypatch.setattr(settings, "alert_ai_summary", True)
    monkeypatch.setattr(ai_client, "get_agent_provider", lambda: fake_ai)
    # run the "background thread" inline so the test can see the email
    import threading
    monkeypatch.setattr(threading.Thread, "start", lambda self: self.run())
    return fake_ai


def test_ai_tip_added_when_its_figures_are_real(client, auth_headers, croma, create_tx, ai_tip_on, sent_emails):
    ai_tip_on.steps = [ChatStep(text="Consider setting a Shopping budget so a 12000.00 purchase doesn't surprise you.")]
    create_tx(auth_headers, croma, amount="12000.00", description="Croma", transaction_date=TODAY.isoformat())
    assert "Tip: Consider setting a Shopping budget" in unusual(sent_emails)[0]["body"]


def test_ai_tip_with_invented_figures_is_dropped(client, auth_headers, croma, create_tx, ai_tip_on, sent_emails):
    ai_tip_on.steps = [ChatStep(text="You could save 99,999.00 by skipping this.")]
    create_tx(auth_headers, croma, amount="12000.00", description="Croma", transaction_date=TODAY.isoformat())
    body = unusual(sent_emails)[0]["body"]
    assert "Tip:" not in body and "99,999" not in body
