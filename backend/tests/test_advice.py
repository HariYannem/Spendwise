"""SW-28 / SW-29: assistant advice (where to cut costs, affordability, subscriptions) and routing."""

from datetime import date, timedelta

import pytest

from app.services.ml.assistant import classify_intent


def _ask(client, headers, question: str) -> str:
    resp = client.post("/api/ai/chat", json={"messages": [{"role": "user", "content": question}]}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["reply"]


def _month_start(offset: int) -> date:
    first = date.today().replace(day=1)
    y, m = divmod(first.year * 12 + first.month - 1 + offset, 12)
    return date(y, m + 1, 1)


@pytest.fixture
def history(client, auth_headers, categories, create_tx):
    """Three earlier months of steady spending, then a month with shopping well above usual."""
    food, shop, rent = categories["Food & Dining"]["id"], categories["Shopping"]["id"], categories["Housing"]["id"]
    subs = categories["Subscriptions"]["id"]
    for back in (3, 2, 1):
        d = _month_start(-back) + timedelta(days=4)
        create_tx(auth_headers, food, amount="3000.00", description="Groceries", transaction_date=d.isoformat())
        create_tx(auth_headers, shop, amount="1000.00", description="Clothes", transaction_date=d.isoformat())
        create_tx(auth_headers, rent, amount="15000.00", description="Rent", transaction_date=d.isoformat())
        create_tx(auth_headers, subs, amount="649.00", description="Netflix", transaction_date=d.isoformat())
    today = date.today().isoformat()
    create_tx(auth_headers, shop, amount="6000.00", description="New phone", transaction_date=today)
    create_tx(auth_headers, rent, amount="15000.00", description="Rent", transaction_date=today)
    for _ in range(4):
        create_tx(auth_headers, food, amount="400.00", description="Swiggy", transaction_date=today)
    create_tx(auth_headers, categories["Salary"]["id"], amount="80000.00", description="Salary",
              transaction_type="income", transaction_date=today)


@pytest.mark.parametrize(
    "question,intent",
    [
        ("where can I cut down costs?", "save_tips"),
        ("how can I save more next month?", "save_tips"),
        ("what should I spend less on", "save_tips"),
        ("why is my spending so high", "save_tips"),
        ("am I spending too much on food?", "spending_check"),
        ("is my spending normal", "spending_check"),
        ("can I afford a 10000 phone?", "afford"),
        ("how much money do I have left this month", "left"),
        ("give me a summary of this month", "summary"),
        ("which subscriptions do I have", "subscriptions"),
        ("how much did I spend yesterday", "spending"),
    ],
)
def test_routing(question, intent):
    assert classify_intent(question)[0] == intent


def test_where_to_cut_costs_is_personal(client, auth_headers, history):
    reply = _ask(client, auth_headers, "Where can I cut down costs next month?")
    assert reply.startswith("Here's where you could save about")
    assert "Shopping" in reply and "above your usual INR 1,000.00" in reply
    assert "Swiggy 4 times" in reply
    assert "Housing" not in reply.split("Suggested limits")[0]  # rent is essential, not a cut
    assert "Suggested limits for next month" in reply
    # Different advice question, different answer type from the summary.
    assert reply != _ask(client, auth_headers, "give me a summary of this month")


def test_spending_check_compares_with_usual(client, auth_headers, history):
    reply = _ask(client, auth_headers, "Am I spending too much on shopping?")
    assert reply.startswith("Yes, it's higher than usual")
    assert "INR 6,000.00 so far" in reply


def test_affordability(client, auth_headers, history):
    assert _ask(client, auth_headers, "Can I afford a 5000 phone?").startswith("Yes, comfortably")
    assert _ask(client, auth_headers, "can I afford a 500000 car?").startswith("Not comfortably this month")
    assert "Tell me the price" in _ask(client, auth_headers, "can I afford a new phone?")


def test_money_left(client, auth_headers, history):
    reply = _ask(client, auth_headers, "how much money do I have left this month?")
    assert "INR 80,000.00 income minus INR 22,600.00 spent" in reply


def test_subscriptions_need_similar_repeating_amounts(client, auth_headers, history):
    reply = _ask(client, auth_headers, "which subscriptions do I have?")
    assert "Netflix (Subscriptions): INR 649.00" in reply
    assert "Rent (Housing): INR 15,000.00" in reply
    assert "Clothes" in reply  # same amount every month
    assert "New Phone" not in reply


def test_advice_without_any_data(client, auth_headers):
    assert "nothing to cut back on" in _ask(client, auth_headers, "where can I save money?")


def test_answers_include_follow_up_questions(client, auth_headers, history):
    assert "You could also ask:" in _ask(client, auth_headers, "how much did I spend this month?")
