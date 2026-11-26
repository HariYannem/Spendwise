"""SW-24 budget suggestions (SpendWise's own rules)."""

from decimal import Decimal

import pytest

from app.services.budget_suggestions import round_up_nice


@pytest.mark.parametrize(
    "amount,expected",
    [("0", "0.00"), ("1", "50.00"), ("433.33", "450.00"), ("1000", "1000.00"), ("1001", "1100.00"),
     ("12345", "12500.00"), ("61000.01", "62000.00")],
)
def test_round_up_nice(amount, expected):
    assert round_up_nice(Decimal(amount)) == Decimal(expected)


def test_suggestions_need_recent_history(client, auth_headers):
    body = client.get("/api/budgets/suggestions?month=2026-11", headers=auth_headers).json()
    assert body["available"] is False
    assert "last 3 months" in body["reason"]


def test_suggestions_average_last_three_months(client, auth_headers, other_headers, categories, create_tx):
    food, shop, salary = categories["Food & Dining"]["id"], categories["Shopping"]["id"], categories["Salary"]["id"]
    # Aug, Sep, Oct have data. Food: 3000 + 4000 + 6000 -> avg 4333.33 -> 4400.
    create_tx(auth_headers, food, amount="3000.00", transaction_date="2026-08-10")
    create_tx(auth_headers, food, amount="4000.00", transaction_date="2026-09-10")
    create_tx(auth_headers, food, amount="6000.00", transaction_date="2026-10-10")
    # Shopping only once: 900 / 3 months -> 300.
    create_tx(auth_headers, shop, amount="900.00", transaction_date="2026-09-15")
    # Income isn't budgeted; the current month and older months aren't used.
    create_tx(auth_headers, salary, amount="50000.00", transaction_type="income", transaction_date="2026-10-01")
    create_tx(auth_headers, food, amount="99999.00", transaction_date="2026-11-02")
    create_tx(auth_headers, food, amount="99999.00", transaction_date="2026-07-02")
    # Another user's spending is ignored.
    create_tx(other_headers, food, amount="88888.00", transaction_date="2026-10-02")
    client.post("/api/budgets", json={"category_id": food, "month": "2026-11", "amount": "3500.00"}, headers=auth_headers)

    body = client.get("/api/budgets/suggestions?month=2026-11", headers=auth_headers).json()
    assert body["available"] is True
    assert body["months_used"] == ["2026-08", "2026-09", "2026-10"]
    by_name = {s["category"]["name"]: s for s in body["suggestions"]}
    assert set(by_name) == {"Food & Dining", "Shopping"}

    f = by_name["Food & Dining"]
    assert (f["average"], f["suggested"], f["last_month"], f["current_budget"]) == ("4333.33", "4400.00", "6000.00", "3500.00")
    assert [m["amount"] for m in f["monthly"]] == ["3000.00", "4000.00", "6000.00"]
    s = by_name["Shopping"]
    assert (s["average"], s["suggested"], s["current_budget"]) == ("300.00", "300.00", None)
    assert body["total_suggested"] == "4700.00"
    # Nothing was saved by asking.
    budgets = client.get("/api/budgets?month=2026-11", headers=auth_headers).json()["budgets"]
    assert [b["amount"] for b in budgets] == ["3500.00"]


def test_apply_creates_and_updates_budgets(client, auth_headers, categories):
    food, shop = categories["Food & Dining"]["id"], categories["Shopping"]["id"]
    client.post("/api/budgets", json={"category_id": food, "month": "2026-11", "amount": "3500.00"}, headers=auth_headers)
    resp = client.post(
        "/api/budgets/apply-suggestions",
        json={"month": "2026-11", "items": [{"category_id": food, "amount": "4400.00"}, {"category_id": shop, "amount": "300"}]},
        headers=auth_headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"month": "2026-11", "created": 1, "updated": 1}
    budgets = {b["category"]["name"]: b for b in client.get("/api/budgets?month=2026-11", headers=auth_headers).json()["budgets"]}
    assert budgets["Food & Dining"]["amount"] == "4400.00"
    assert budgets["Shopping"]["amount"] == "300.00"
    assert budgets["Shopping"]["alert_threshold"] == 80


def test_apply_is_all_or_nothing_and_validated(client, auth_headers, other_headers, categories):
    food = categories["Food & Dining"]["id"]
    bob = client.post("/api/categories", json={"name": "Bob Only", "transaction_type": "expense"}, headers=other_headers).json()
    for items, code in [
        ([{"category_id": food, "amount": "100"}, {"category_id": bob["id"], "amount": "100"}], 400),
        ([{"category_id": categories["Salary"]["id"], "amount": "100"}], 400),
        ([{"category_id": food, "amount": "100"}, {"category_id": food, "amount": "200"}], 400),
        ([{"category_id": food, "amount": "-5"}], 422),
        ([{"category_id": food, "amount": "10.555"}], 422),
        ([], 422),
    ]:
        resp = client.post("/api/budgets/apply-suggestions", json={"month": "2026-11", "items": items}, headers=auth_headers)
        assert resp.status_code == code, (items, resp.text)
    assert client.get("/api/budgets?month=2026-11", headers=auth_headers).json()["budgets"] == []
