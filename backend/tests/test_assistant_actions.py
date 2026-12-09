"""Assistant actions: propose -> user confirms -> saved through the normal endpoints."""

import json
from datetime import date, timedelta

import pytest

import app.services.ai.agent as agent_module
from app.core.config import settings
from app.services.ai.providers.base import ChatStep, ToolCall


def ask(client, headers, text):
    resp = client.post("/api/ai/chat", json={"messages": [{"role": "user", "content": text}]}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def confirm(client, headers, action):
    """Do exactly what the page's Confirm button does."""
    h = dict(headers)
    if action.get("idempotency_key"):
        h["Idempotency-Key"] = action["idempotency_key"]
    return client.request(action["method"], "/api" + action["path"], json=action["body"], headers=h)


def tx_count(client, headers):
    return client.get("/api/transactions", headers=headers).json()["total"]


def make_goal(client, headers, name="Goa trip", target="50000.00"):
    resp = client.post("/api/goals", json={"name": name, "target_amount": target}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


# --- quick actions: rules, instant, no model ------------------------------------------------


def test_add_transaction_is_proposed_not_saved_then_saved_on_confirm(client, auth_headers, categories):
    before = tx_count(client, auth_headers)
    data = ask(client, auth_headers, "add 450 swiggy yesterday upi")
    assert len(data["actions"]) == 1
    action = data["actions"][0]
    assert action["kind"] == "add_transaction" and action["path"] == "/transactions"
    assert action["body"]["amount"] == "450.00"
    assert action["body"]["transaction_date"] == (date.today() - timedelta(days=1)).isoformat()
    assert action["body"]["payment_method"] == "upi"
    assert tx_count(client, auth_headers) == before  # nothing saved yet

    assert confirm(client, auth_headers, action).status_code == 201
    assert confirm(client, auth_headers, action).status_code in (200, 201)  # double click
    assert tx_count(client, auth_headers) == before + 1  # saved exactly once


def test_set_budget_creates_then_changes(client, auth_headers, categories):
    first = ask(client, auth_headers, "set my food budget to 8000")["actions"][0]
    assert first["method"] == "POST" and first["body"]["amount"] == "8000.00"
    assert confirm(client, auth_headers, first).status_code == 201

    second = ask(client, auth_headers, "change food budget to 9k")["actions"][0]
    assert second["method"] == "PATCH" and second["title"] == "Change budget"
    assert "8,000.00 → INR 9,000.00" in second["details"][1]
    assert confirm(client, auth_headers, second).status_code == 200
    budgets = client.get("/api/budgets", headers=auth_headers).json()["budgets"]
    assert [b["amount"] for b in budgets if b["category"]["name"] == "Food & Dining"] == ["9000.00"]


def test_goal_deposit(client, auth_headers):
    goal = make_goal(client, auth_headers)
    action = ask(client, auth_headers, "put 2000 in my goa trip goal")["actions"][0]
    assert action["kind"] == "goal_deposit" and action["path"] == f"/goals/{goal['id']}/contribute"
    assert confirm(client, auth_headers, action).status_code == 200
    assert client.get(f"/api/goals/{goal['id']}", headers=auth_headers).json()["current_amount"] == "2000.00"


@pytest.mark.parametrize("text, name, target, target_date", [
    ("Add goa trip to savings goal with amount 50000/-", "Goa trip", "50000.00", None),
    ("create a savings goal for new laptop of 80k by March 2027", "New laptop", "80000.00", "2027-03-01"),
    ("new goal Emergency fund 100000 in 6 months", "Emergency fund", "100000.00", "auto"),
])
def test_new_savings_goal_is_a_goal_card_not_an_expense(client, auth_headers, categories, text, name, target, target_date):
    before = tx_count(client, auth_headers)
    action = ask(client, auth_headers, text)["actions"][0]
    assert action["kind"] == "create_goal" and action["method"] == "POST" and action["path"] == "/goals"
    assert action["body"]["name"] == name and action["body"]["target_amount"] == target
    if target_date == "auto":
        assert action["body"]["target_date"] > date.today().isoformat()
    else:
        assert action["body"].get("target_date") == target_date
    assert confirm(client, auth_headers, action).status_code == 201
    assert name in [g["name"] for g in client.get("/api/goals", headers=auth_headers).json()]
    assert tx_count(client, auth_headers) == before  # no expense was added


def test_add_money_to_each_goal(client, auth_headers):
    laptop = make_goal(client, auth_headers, name="Laptop", target="100000.00")
    dyson = make_goal(client, auth_headers, name="Dyson", target="60000.00")
    done = make_goal(client, auth_headers, name="Done", target="100.00")
    client.post(f"/api/goals/{done['id']}/contribute", json={"amount": "100.00"}, headers=auth_headers)
    actions = ask(client, auth_headers, "add 1000/- to each of my savings goals")["actions"]
    assert [a["path"] for a in actions] == [f"/goals/{laptop['id']}/contribute", f"/goals/{dyson['id']}/contribute"]
    for a in actions:
        assert confirm(client, auth_headers, a).status_code == 200
    goals = {g["name"]: g["current_amount"] for g in client.get("/api/goals", headers=auth_headers).json()}
    assert goals == {"Laptop": "1000.00", "Dyson": "1000.00", "Done": "100.00"}


@pytest.mark.parametrize("text", [
    "add 5000 each to all savings goals",
    "add 5000 in each all savings goal",
    "put 5k in every goal",
    "add 5000/- to both goals",
])
def test_each_goal_wordings_add_money_never_create_a_goal(client, auth_headers, text):
    make_goal(client, auth_headers, name="Laptop", target="100000.00")
    make_goal(client, auth_headers, name="Dyson", target="60000.00")
    actions = ask(client, auth_headers, text)["actions"]
    assert [a["kind"] for a in actions] == ["goal_deposit", "goal_deposit"]
    assert {a["body"]["amount"] for a in actions} == {"5000.00"}


def test_amount_after_verb_never_creates_a_goal(client, auth_headers):
    make_goal(client, auth_headers, name="Laptop", target="100000.00")
    data = ask(client, auth_headers, "add 5000 to savings goal")
    assert data["actions"] == [] and "Which goal should the money go to?" in data["reply"]


def test_different_amounts_for_several_goals(client, auth_headers):
    laptop = make_goal(client, auth_headers, name="Laptop", target="100000.00")
    dyson = make_goal(client, auth_headers, name="Dyson", target="60000.00")
    actions = ask(client, auth_headers, "add 2000 to laptop and 3k to dyson goal")["actions"]
    assert [(a["path"], a["body"]["amount"]) for a in actions] == [
        (f"/goals/{laptop['id']}/contribute", "2000.00"), (f"/goals/{dyson['id']}/contribute", "3000.00")]
    data = ask(client, auth_headers, "add 2000 to laptop and 3000 to bike goal")
    assert data["actions"] == [] and "Your goals are: Dyson, Laptop" in data["reply"]


def test_goal_messages_never_become_expenses(client, auth_headers, categories):
    make_goal(client, auth_headers)
    data = ask(client, auth_headers, "add 2000 to my bike goal")       # no such goal
    assert data["actions"] == [] and 'create a bike goal of 2000' in data["reply"]
    data = ask(client, auth_headers, "create goa trip goal of 30000")  # already exists
    assert data["actions"] == [] and "already have a savings goal called Goa trip" in data["reply"]


@pytest.mark.parametrize("text", [
    "How much did I spend on food?",
    "Can I add a budget?",
    "add lunch",                                      # no amount
    "add 450 swiggy and set food budget to 8000",     # two changes: left to the agent
])
def test_questions_and_unclear_requests_are_not_quick_actions(client, auth_headers, categories, text):
    assert ask(client, auth_headers, text)["actions"] == []


def test_confirm_cannot_touch_another_users_goal(client, auth_headers, other_headers):
    make_goal(client, other_headers, name="Other goal")
    data = ask(client, auth_headers, "put 2000 in other goal")
    assert all(a["kind"] != "goal_deposit" for a in data["actions"])


# --- agent: proposals and the higher-level lookups -----------------------------------------


@pytest.fixture
def agent(monkeypatch, fake_ai):
    from app.services.ai import client as ai_client

    monkeypatch.setattr(settings, "ai_assistant_mode", "agent")
    monkeypatch.setattr(ai_client, "get_agent_provider", lambda: fake_ai)
    return fake_ai


def results(fake_ai, call_index):
    convo = fake_ai.calls[call_index]["convo"]
    return [r for e in convo if e.get("role") == "tool" for r in e["results"]]


def test_agent_prepares_several_changes_from_one_sentence(client, auth_headers, categories, agent):
    before = tx_count(client, auth_headers)
    agent.steps = [
        ChatStep(tool_calls=[
            ToolCall("c1", "propose_transaction", {"amount": 450, "description": "Swiggy", "category": "food"}),
            ToolCall("c2", "propose_budget", {"category": "Food & Dining", "amount": 8000}),
        ]),
        ChatStep(text="I've prepared both. Check them and press Confirm."),
    ]
    data = ask(client, auth_headers, "add 450 swiggy and set food budget to 8000")
    assert data["answered_by"] == "agent"
    assert [a["kind"] for a in data["actions"]] == ["add_transaction", "set_budget"]
    assert "NOT saved" in results(agent, 1)[0].content
    assert tx_count(client, auth_headers) == before
    for a in data["actions"]:
        assert confirm(client, auth_headers, a).status_code == 201


def test_agent_gets_an_error_for_a_bad_proposal(client, auth_headers, categories, agent):
    agent.steps = [
        ChatStep(tool_calls=[ToolCall("c1", "propose_transaction",
                                      {"amount": -5, "description": "x", "category": "food"})]),
        ChatStep(tool_calls=[ToolCall("c2", "propose_budget", {"category": "Nonexistent thing", "amount": 100})]),
        ChatStep(text="Sorry, I couldn't prepare that."),
    ]
    data = ask(client, auth_headers, "add -5 and a budget for a nonexistent thing and set it")
    assert data["actions"] == []
    assert results(agent, 1)[0].is_error and "more than 0" in results(agent, 1)[0].content
    assert results(agent, 2)[-1].is_error and "Choose one of" in results(agent, 2)[-1].content


def test_compare_with_budget_lookup_does_the_comparison(client, auth_headers, categories, create_tx, agent):
    food = categories["Food & Dining"]["id"]
    create_tx(auth_headers, food, amount="900.00", description="Groceries", transaction_date=date.today().isoformat())
    client.post("/api/budgets", json={"category_id": food, "month": date.today().strftime("%Y-%m"), "amount": "500.00"},
                headers=auth_headers)
    agent.steps = [ChatStep(tool_calls=[ToolCall("c1", "compare_category_with_budget", {"category": "food", "months": 2})]),
                   ChatStep(text="This month you're over your food budget by 400.00.")]
    data = ask(client, auth_headers, "compare my food spending with my budget")
    rows = json.loads(results(agent, 1)[0].content)["months"]
    assert rows[-1]["result"] == "over budget by 400.00" and rows[0]["result"] == "no budget set"
    assert data["answered_by"] == "agent"


def test_affordability_lookup_includes_savings_goals(client, auth_headers, categories, create_tx, agent):
    salary = categories["Salary"]["id"]
    create_tx(auth_headers, salary, amount="50000.00", description="Salary", transaction_type="income",
              transaction_date=date.today().isoformat())
    agent.steps = [ChatStep(tool_calls=[ToolCall("c1", "check_affordability", {"amount": 20000})]),
                   ChatStep(text="Yes.")]
    ask(client, auth_headers, "can I afford a 20000 trip and still hit my goals")
    data = json.loads(results(agent, 1)[0].content)
    assert data["price"] == "20000.00" and "verdict" in data and "savings_goals_needed_per_month" in data


def test_proposals_are_capped(client, auth_headers, categories, agent, monkeypatch):
    monkeypatch.setattr(agent_module, "MAX_ACTIONS", 1)
    agent.steps = [
        ChatStep(tool_calls=[ToolCall(f"c{i}", "propose_budget", {"category": "food", "amount": 100 + i}) for i in range(2)]),
        ChatStep(text="Prepared one."),
    ]
    data = ask(client, auth_headers, "set food budget to 100 and also set it to 101")
    assert len(data["actions"]) == 1


@pytest.mark.parametrize("text, month_offset", [
    ("add 40000/- budget for food for dec month", None),
    ("create a budget of 5k for food next month", 1),
    ("add 8000 budget for food", 0),
])
def test_budget_wordings_become_budget_proposals(client, auth_headers, categories, text, month_offset):
    action = ask(client, auth_headers, text)["actions"][0]
    assert action["kind"] == "set_budget"
    assert action["body"]["category_id"] == categories["Food & Dining"]["id"]
    if month_offset is not None:
        from app.utils.dates import add_months

        expected = add_months(date.today().replace(day=1), month_offset).strftime("%Y-%m")
        assert action["body"]["month"] == expected
    else:
        assert action["body"]["month"].endswith("-12")


def test_budget_without_a_category_is_never_read_as_a_transaction(client, auth_headers, categories):
    data = ask(client, auth_headers, "add 40000/- budget for dec month")
    assert data["actions"] == []  # asks instead of guessing
    assert data["reply"].startswith("Which category should the 40,000.00 budget be for?")


def test_spent_without_i_is_an_instant_command(client, auth_headers, categories):
    data = ask(client, auth_headers, "spent 2500/- on food on 6th dec.")
    action = data["actions"][0]
    assert data.get("answered_by", "assistant") == "assistant"  # rules, not the model
    assert action["body"]["amount"] == "2500.00"
    assert action["body"]["category_id"] == categories["Food & Dining"]["id"]
    assert action["body"]["transaction_date"].endswith("-12-06")
    assert action["body"]["payment_method"] is None  # not mentioned, not invented


def test_agent_cannot_invent_a_payment_method(client, auth_headers, categories, agent):
    agent.steps = [
        ChatStep(tool_calls=[ToolCall("c1", "propose_transaction", {
            "amount": 2500, "description": "Food", "category": "food", "payment_method": "upi"})]),
        ChatStep(tool_calls=[ToolCall("c2", "propose_transaction", {
            "amount": 300, "description": "Auto", "category": "Transportation", "payment_method": "upi"})]),
        ChatStep(text="Prepared both."),
    ]
    data = ask(client, auth_headers, "spent 2500 on food and 300 on auto, set it up and add both")
    assert [a["body"]["payment_method"] for a in data["actions"]] == [None, None]


def test_agent_keeps_a_payment_method_the_user_gave(client, auth_headers, categories, agent):
    agent.steps = [
        ChatStep(tool_calls=[ToolCall("c1", "propose_transaction", {
            "amount": 2500, "description": "Food", "category": "food", "payment_method": "upi"})]),
        ChatStep(text="Prepared it."),
    ]
    data = ask(client, auth_headers, "spent 2500 on food by credit card and 300 on auto, add them")
    assert data["actions"][0]["body"]["payment_method"] == "credit_card"


def test_spending_story_becomes_a_card_with_a_guessed_date(client, auth_headers, categories):
    action = ask(client, auth_headers, "Went to Kashi last week and spent 15000/-")["actions"][0]
    assert action["body"]["amount"] == "15000.00"
    assert action["body"]["category_id"] == categories["Travel"]["id"]
    assert action["body"]["transaction_date"] == (date.today() - timedelta(days=7)).isoformat()
    assert "Kashi" in action["body"]["description"] and "Week" not in action["body"]["description"]
    assert any("Date guessed" in d for d in action["details"])


def test_named_category_beats_the_models_guess(client, auth_headers, categories):
    action = ask(client, auth_headers, "spent 2500 on food on 6th dec")["actions"][0]
    assert action["body"]["category_id"] == categories["Food & Dining"]["id"]


def test_unclear_category_falls_back_to_other_with_a_note(client, auth_headers, categories):
    action = ask(client, auth_headers, "paid 999 for a zxqv thing")["actions"][0]
    assert action["body"]["category_id"] == categories["Other Expense"]["id"]
    assert any("Press Edit" in d for d in action["details"])


@pytest.mark.parametrize("text", ["I spent too much on food this month", "How much did I spend last week?"])
def test_talk_about_spending_is_not_recorded(client, auth_headers, categories, text):
    assert ask(client, auth_headers, text)["actions"] == []
