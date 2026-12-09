"""Budget alert emails: once per level, only when a line is crossed, never blocking a save."""

from datetime import date

import pytest

import app.services.budget_alerts as budget_alerts
from app.services.email import EmailError

TODAY = date.today()
MONTH = TODAY.strftime("%Y-%m")


@pytest.fixture
def food(categories):
    return categories["Food & Dining"]["id"]


def set_budget(client, headers, category_id, amount="1000.00", threshold=80):
    resp = client.post("/api/budgets", json={"category_id": category_id, "month": MONTH, "amount": amount,
                                             "alert_threshold": threshold}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def spend(create_tx, headers, category_id, amount, description="Groceries", **kw):
    return create_tx(headers, category_id, amount=amount, description=description,
                     transaction_date=TODAY.isoformat(), **kw)


def test_warning_then_over_budget_each_emailed_once(client, auth_headers, food, create_tx, sent_emails):
    set_budget(client, auth_headers, food)
    spend(create_tx, auth_headers, food, "500.00")
    assert sent_emails == []                                    # 50%: nothing

    spend(create_tx, auth_headers, food, "350.00", description="Big shop")
    assert len(sent_emails) == 1                                # 85%: warning
    warn = sent_emails[0]
    assert warn["to"] == "alice@example.com"
    assert warn["subject"] == "SpendWise: Food & Dining has reached 85% of its budget"
    assert "INR 150.00 is left" in warn["body"] and "Big shop, INR 350.00" in warn["body"]

    spend(create_tx, auth_headers, food, "50.00")
    assert len(sent_emails) == 1                                # still warning: no repeat

    spend(create_tx, auth_headers, food, "300.00", description="Party")
    assert len(sent_emails) == 2                                # 120%: over budget
    over = sent_emails[1]
    assert over["subject"].startswith("SpendWise: Food & Dining is over budget for")
    assert "by INR 200.00" in over["body"] and "/budgets" in over["body"]

    spend(create_tx, auth_headers, food, "10.00")
    assert len(sent_emails) == 2                                # no repeat


def test_jumping_straight_over_sends_only_the_over_budget_email(client, auth_headers, food, create_tx, sent_emails):
    set_budget(client, auth_headers, food)
    spend(create_tx, auth_headers, food, "1500.00")
    assert [e["subject"].split(" is ")[-1][:4] for e in sent_emails] == ["over"]


def test_dropping_back_and_crossing_again_alerts_again(client, auth_headers, food, create_tx, sent_emails):
    set_budget(client, auth_headers, food)
    tx = spend(create_tx, auth_headers, food, "1200.00")
    assert len(sent_emails) == 1
    assert client.delete(f"/api/transactions/{tx['id']}", headers=auth_headers).status_code == 204
    spend(create_tx, auth_headers, food, "1100.00")
    assert len(sent_emails) == 2


def test_lowering_a_budget_can_trigger_an_alert(client, auth_headers, food, create_tx, sent_emails):
    budget = set_budget(client, auth_headers, food, amount="5000.00")
    spend(create_tx, auth_headers, food, "900.00")
    assert sent_emails == []
    client.patch(f"/api/budgets/{budget['id']}", json={"amount": "800.00"}, headers=auth_headers)
    assert len(sent_emails) == 1 and "over budget" in sent_emails[0]["subject"]


def test_income_and_other_months_do_not_alert(client, auth_headers, categories, food, create_tx, sent_emails):
    set_budget(client, auth_headers, food)
    create_tx(auth_headers, food, amount="5000.00", transaction_date="2020-01-15")  # other month, no budget
    create_tx(auth_headers, categories["Salary"]["id"], amount="90000.00", transaction_type="income",
              transaction_date=TODAY.isoformat())
    assert sent_emails == []


def test_switched_off_users_get_no_email(client, auth_headers, food, create_tx, sent_emails):
    resp = client.patch("/api/auth/me", json={"email_alerts": False}, headers=auth_headers)
    assert resp.status_code == 200 and resp.json()["email_alerts"] is False
    set_budget(client, auth_headers, food)
    spend(create_tx, auth_headers, food, "2000.00")
    assert sent_emails == []


def test_alerts_are_on_by_default(client, auth_headers):
    assert client.get("/api/auth/me", headers=auth_headers).json()["email_alerts"] is True


def test_email_failure_never_breaks_the_save_and_retries_later(client, auth_headers, food, create_tx, monkeypatch, sent_emails):
    attempts = []

    def broken(to, subject, body):
        attempts.append(subject)
        raise EmailError("SMTP down")

    monkeypatch.setattr(budget_alerts, "send_email", broken)
    set_budget(client, auth_headers, food)
    spend(create_tx, auth_headers, food, "1500.00")   # saved fine (201) even though the email failed
    assert len(attempts) == 1
    spend(create_tx, auth_headers, food, "10.00")     # not recorded as sent, so it tries again
    assert len(attempts) == 2


def test_assistant_card_confirm_also_alerts(client, auth_headers, food, sent_emails):
    set_budget(client, auth_headers, food)
    action = client.post("/api/ai/chat", json={"messages": [{"role": "user", "content": "spent 950 on food"}]},
                         headers=auth_headers).json()["actions"][0]
    resp = client.post("/api/transactions", json=action["body"],
                       headers={**auth_headers, "Idempotency-Key": action["idempotency_key"]})
    assert resp.status_code == 201
    assert len(sent_emails) == 1 and "95%" in sent_emails[0]["subject"]
