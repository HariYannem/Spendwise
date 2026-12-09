"""Fix and undo from the Assistant: edit/delete cards for saved transactions, and undo steps on every card."""

from datetime import date, timedelta

import pytest

TODAY = date.today()
YESTERDAY = TODAY - timedelta(days=1)


def ask(client, headers, text):
    resp = client.post("/api/ai/chat", json={"messages": [{"role": "user", "content": text}]}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def send(client, headers, method, path, body, key=None, saved=None):
    """What the page does for Confirm and Undo ("{id}" comes from the save's response)."""
    if saved is not None and "{id}" in path:
        path = path.replace("{id}", saved["id"])
    h = dict(headers)
    if key:
        h["Idempotency-Key"] = key
    return client.request(method, "/api" + path, json=body or None, headers=h)


def confirm(client, headers, action):
    return send(client, headers, action["method"], action["path"], action["body"], action.get("idempotency_key"))


def undo(client, headers, action, saved=None):
    u = action["undo"]
    return send(client, headers, u["method"], u["path"], u["body"], u.get("idempotency_key"), saved)


def txs(client, headers):
    return client.get("/api/transactions", headers=headers).json()["items"]


@pytest.fixture
def some(auth_headers, categories, create_tx):
    food, transport = categories["Food & Dining"]["id"], categories["Transportation"]["id"]
    create_tx(auth_headers, food, amount="450.00", description="Swiggy", transaction_date=YESTERDAY.isoformat())
    create_tx(auth_headers, transport, amount="220.00", description="Uber", transaction_date=YESTERDAY.isoformat())
    create_tx(auth_headers, food, amount="300.00", description="Zomato", transaction_date=TODAY.isoformat())
    return auth_headers


def test_delete_last_transaction_then_undo_brings_it_back(client, some):
    data = ask(client, some, "delete the last transaction")
    [card] = data["actions"]
    assert card["kind"] == "delete_transaction" and card["method"] == "DELETE"
    assert card["details"][0] == "INR 300.00 · Zomato"
    assert len(txs(client, some)) == 3  # nothing changed yet
    assert confirm(client, some, card).status_code == 204
    assert "Zomato" not in [t["description"] for t in txs(client, some)]
    assert undo(client, some, card).status_code == 201
    back = [t for t in txs(client, some) if t["description"] == "Zomato"]
    assert len(back) == 1 and back[0]["amount"] == "300.00" and back[0]["transaction_date"] == TODAY.isoformat()


def test_delete_by_name_and_day(client, some):
    [card] = ask(client, some, "remove the swiggy expense from yesterday")["actions"]
    assert card["details"][0] == "INR 450.00 · Swiggy"


def test_change_amount_then_undo(client, some):
    [card] = ask(client, some, "change the swiggy one to 500")["actions"]
    assert card["kind"] == "edit_transaction" and card["body"] == {"amount": "500.00"}
    assert card["details"][1] == "Amount: INR 450.00 → INR 500.00"
    assert confirm(client, some, card).status_code == 200
    assert [t["amount"] for t in txs(client, some) if t["description"] == "Swiggy"] == ["500.00"]
    assert undo(client, some, card).status_code == 200
    assert [t["amount"] for t in txs(client, some) if t["description"] == "Swiggy"] == ["450.00"]


def test_move_to_another_category(client, some, categories):
    [card] = ask(client, some, "move yesterday's uber to travel")["actions"]
    assert card["details"][1] == "Category: Transportation → Travel"
    assert confirm(client, some, card).status_code == 200
    assert [t["category"]["name"] for t in txs(client, some) if t["description"] == "Uber"] == ["Travel"]


def test_change_date_and_description(client, some):
    [card] = ask(client, some, "change the zomato date to yesterday")["actions"]
    assert card["body"] == {"transaction_date": YESTERDAY.isoformat()}
    [card] = ask(client, some, "rename the last expense to Lunch with team")["actions"]
    assert card["body"] == {"description": "Lunch with team"}


def test_several_matches_give_a_card_each(client, some):
    data = ask(client, some, "delete yesterday's transaction")
    assert len(data["actions"]) == 2 and "Confirm the one you mean" in data["reply"]


def test_nothing_found_or_unclear(client, some):
    assert "couldn't find a transaction" in ask(client, some, "delete the netflix payment")["reply"]
    assert "Tell me what to change it to" in ask(client, some, "change the swiggy one")["reply"]
    assert ask(client, some, "change food budget to 9000")["actions"][0]["kind"] == "set_budget"  # still a budget


def test_cannot_touch_another_users_transaction(client, some, other_headers, categories, create_tx):
    create_tx(other_headers, categories["Food & Dining"]["id"], amount="999.00", description="Dominos",
              transaction_date=TODAY.isoformat())
    assert ask(client, some, "delete the dominos expense")["actions"] == []


def test_new_cards_can_be_undone(client, auth_headers, categories):
    [add] = ask(client, auth_headers, "add 450 swiggy yesterday")["actions"]
    saved = confirm(client, auth_headers, add).json()
    assert undo(client, auth_headers, add, saved).status_code == 204
    assert txs(client, auth_headers) == []

    [budget] = ask(client, auth_headers, "set my food budget to 8000")["actions"]
    saved = confirm(client, auth_headers, budget).json()
    [change] = ask(client, auth_headers, "set my food budget to 9000")["actions"]
    confirm(client, auth_headers, change)
    assert undo(client, auth_headers, change).json()["amount"] == "8000.00"
    assert undo(client, auth_headers, budget, saved).status_code == 204

    [goal] = ask(client, auth_headers, "create a Goa trip goal of 50000")["actions"]
    saved = confirm(client, auth_headers, goal).json()
    [dep] = ask(client, auth_headers, "put 2000 in my goa trip goal")["actions"]
    confirm(client, auth_headers, dep)
    assert undo(client, auth_headers, dep).json()["current_amount"] == "0.00"
    assert undo(client, auth_headers, goal, saved).status_code == 204
