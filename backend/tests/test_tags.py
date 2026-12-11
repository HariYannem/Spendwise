"""Tags and trips: tag CRUD, tagging transactions, filters, trip summaries, bulk tagging,
quick-add #tags, CSV export and assistant answers."""

import uuid


def _tag(client, headers, **body) -> dict:
    resp = client.post("/api/tags", json={"name": "goa-trip", **body}, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _ask(client, headers, question: str) -> dict:
    resp = client.post("/api/ai/chat", json={"messages": [{"role": "user", "content": question}]}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _goa_trip(client, headers, categories, create_tx) -> dict:
    """A Goa trip (19-30 Dec, budget 40,000) with a flight that never mentions Goa, a hotel,
    meals and a cab, plus rent and an untagged lunch at home in the same dates."""
    trip = _tag(client, headers, name="Goa trip", start_date="2026-12-19", end_date="2026-12-30", budget="40000.00")
    ids = [trip["id"]]
    create_tx(headers, categories["Travel"]["id"], description="Flight tickets IndiGo - holiday", amount="9859.00",
              transaction_date="2026-12-19", tag_ids=ids)
    create_tx(headers, categories["Travel"]["id"], description="Hotel booking MakeMyTrip - Goa", amount="9805.00",
              transaction_date="2026-12-27", tag_ids=ids)
    create_tx(headers, categories["Food & Dining"]["id"], description="Beach shack dinner", amount="2400.00",
              transaction_date="2026-12-21", tag_ids=ids)
    create_tx(headers, categories["Transportation"]["id"], description="Scooter rental", amount="1500.00",
              transaction_date="2026-12-22", tag_ids=ids)
    create_tx(headers, categories["Housing"]["id"], description="House rent", amount="22000.00", transaction_date="2026-12-20")
    create_tx(headers, categories["Food & Dining"]["id"], description="Lunch at home city", amount="300.00",
              transaction_date="2026-12-10")
    return trip


# --- tags ---------------------------------------------------------------------------------


def test_create_list_update_and_delete_tags(client, auth_headers, categories, create_tx):
    wedding = _tag(client, auth_headers, name="  #Wedding ", color="#ec4899")
    assert wedding["name"] == "Wedding" and wedding["color"] == "#ec4899" and wedding["is_trip"] is False

    trip = _tag(client, auth_headers, name="Kerala trip", start_date="2026-10-01", end_date="2026-10-05", budget="15000")
    assert trip["is_trip"] is True and trip["budget"] == "15000.00"

    listed = client.get("/api/tags", headers=auth_headers).json()
    assert [t["name"] for t in listed] == ["Kerala trip", "Wedding"]  # trips first

    resp = client.patch(f"/api/tags/{wedding['id']}", json={"name": "Sister's wedding"}, headers=auth_headers)
    assert resp.status_code == 200 and resp.json()["name"] == "Sister's wedding"

    # A trip can become a plain tag again.
    resp = client.patch(f"/api/tags/{trip['id']}", json={"start_date": None, "end_date": None, "budget": None},
                        headers=auth_headers)
    assert resp.status_code == 200 and resp.json()["is_trip"] is False

    tx = create_tx(auth_headers, categories["Shopping"]["id"], tag_ids=[wedding["id"]])
    assert client.delete(f"/api/tags/{wedding['id']}", headers=auth_headers).status_code == 204
    # Deleting a tag keeps its transactions.
    kept = client.get(f"/api/transactions/{tx['id']}", headers=auth_headers).json()
    assert kept["tags"] == []


def test_tag_names_are_unique_ignoring_case_and_dashes(client, auth_headers):
    _tag(client, auth_headers, name="Goa trip")
    for name in ("goa trip", "GOA-TRIP", "goa_trip"):
        resp = client.post("/api/tags", json={"name": name}, headers=auth_headers)
        assert resp.status_code == 409, name


def test_tag_validation(client, auth_headers):
    bad = [
        {"name": ""},
        {"name": "x" * 41},
        {"name": "<script>"},
        {"name": "Trip", "start_date": "2026-12-19"},  # dates come in pairs
        {"name": "Trip", "start_date": "2026-12-19", "end_date": "2026-12-01"},
        {"name": "Trip", "budget": "5000"},  # a budget needs trip dates
        {"name": "Trip", "start_date": "2026-01-01", "end_date": "2026-12-31", "budget": "0"},
    ]
    for body in bad:
        assert client.post("/api/tags", json=body, headers=auth_headers).status_code == 422, body


def test_tags_are_private(client, auth_headers, other_headers, categories, create_tx):
    mine = _tag(client, auth_headers)
    assert client.get(f"/api/tags/{mine['id']}", headers=other_headers).status_code == 404
    assert client.patch(f"/api/tags/{mine['id']}", json={"name": "x"}, headers=other_headers).status_code == 404
    assert client.delete(f"/api/tags/{mine['id']}", headers=other_headers).status_code == 404
    assert client.get(f"/api/tags/{mine['id']}/summary", headers=other_headers).status_code == 404
    assert client.get("/api/tags", headers=other_headers).json() == []

    # Bob can't put Alice's tag on his transaction.
    body = {"category_id": categories["Shopping"]["id"], "description": "x", "amount": "10.00",
            "transaction_type": "expense", "transaction_date": "2026-11-05", "tag_ids": [mine["id"]]}
    resp = client.post("/api/transactions", json=body, headers=other_headers)
    assert resp.status_code == 400 and resp.json()["detail"] == "Tag not found"

    # ...nor tag Alice's transactions in bulk with his own tag.
    alice_tx = create_tx(auth_headers, categories["Shopping"]["id"])
    bobs = _tag(client, other_headers, name="bob")
    resp = client.post(f"/api/tags/{bobs['id']}/transactions", json={"add": [alice_tx["id"]]}, headers=other_headers)
    assert resp.json()["added"] == 0
    assert client.get(f"/api/transactions/{alice_tx['id']}", headers=auth_headers).json()["tags"] == []


# --- tagging transactions -----------------------------------------------------------------


def test_transactions_carry_tags_and_can_be_filtered_by_tag(client, auth_headers, categories, create_tx):
    goa = _tag(client, auth_headers, name="goa-trip")
    work = _tag(client, auth_headers, name="work", color="#3b82f6")
    tx = create_tx(auth_headers, categories["Travel"]["id"], tag_ids=[work["id"], goa["id"]])
    assert [t["name"] for t in tx["tags"]] == ["goa-trip", "work"]
    create_tx(auth_headers, categories["Travel"]["id"], description="Untagged")

    listed = client.get("/api/transactions", params={"tag_id": goa["id"]}, headers=auth_headers).json()
    assert listed["total"] == 1 and listed["items"][0]["id"] == tx["id"] and listed["total_expense"] == "100.00"

    # PATCH replaces the tags; leaving tag_ids out keeps them; [] clears them.
    resp = client.patch(f"/api/transactions/{tx['id']}", json={"tag_ids": [work["id"]]}, headers=auth_headers)
    assert [t["name"] for t in resp.json()["tags"]] == ["work"]
    resp = client.patch(f"/api/transactions/{tx['id']}", json={"amount": "250.00"}, headers=auth_headers)
    assert [t["name"] for t in resp.json()["tags"]] == ["work"]
    resp = client.patch(f"/api/transactions/{tx['id']}", json={"tag_ids": []}, headers=auth_headers)
    assert resp.json()["tags"] == []


def test_unknown_tag_id_is_rejected(client, auth_headers, categories):
    body = {"category_id": categories["Shopping"]["id"], "description": "x", "amount": "10.00",
            "transaction_type": "expense", "transaction_date": "2026-11-05", "tag_ids": [str(uuid.uuid4())]}
    resp = client.post("/api/transactions", json=body, headers=auth_headers)
    assert resp.status_code == 400 and resp.json()["detail"] == "Tag not found"


def test_idempotent_create_compares_tags(client, auth_headers, categories):
    tag = _tag(client, auth_headers)
    body = {"category_id": categories["Travel"]["id"], "description": "Flight", "amount": "5000.00",
            "transaction_type": "expense", "transaction_date": "2026-12-19", "tag_ids": [tag["id"]]}
    headers = {**auth_headers, "Idempotency-Key": str(uuid.uuid4())}
    first = client.post("/api/transactions", json=body, headers=headers)
    retry = client.post("/api/transactions", json=body, headers=headers)
    assert first.status_code == retry.status_code == 201 and first.json()["id"] == retry.json()["id"]
    assert client.post("/api/transactions", json={**body, "tag_ids": []}, headers=headers).status_code == 409


def test_csv_export_includes_tags(client, auth_headers, categories, create_tx):
    tag = _tag(client, auth_headers)
    create_tx(auth_headers, categories["Travel"]["id"], description="Flight", tag_ids=[tag["id"]])
    csv_text = client.get("/api/reports/monthly/export", params={"month": "2026-11"}, headers=auth_headers).text
    lines = csv_text.strip().splitlines()
    assert lines[0].endswith(",Tags") and lines[1].endswith(",goa-trip")


# --- trips ---------------------------------------------------------------------------------


def test_trip_summary(client, auth_headers, categories, create_tx):
    trip = _goa_trip(client, auth_headers, categories, create_tx)
    s = client.get(f"/api/tags/{trip['id']}/summary", headers=auth_headers).json()
    assert s["total_spent"] == "23564.00"  # 9859 + 9805 + 2400 + 1500, not the rent or home lunch
    assert s["expense_count"] == 4
    assert s["days"] == 12
    assert s["per_day"] == "1963.67"
    assert s["budget_remaining"] == "16436.00" and s["budget_percent"] == "58.9"
    assert [(c["name"], c["amount"]) for c in s["by_category"]] == [
        ("Travel", "19664.00"), ("Food & Dining", "2400.00"), ("Transportation", "1500.00")]
    assert s["top_expenses"][0]["description"] == "Flight tickets IndiGo - holiday"
    assert s["tag"]["transaction_count"] == 4 and s["tag"]["total_spent"] == "23564.00"


def test_trip_candidates_and_bulk_tagging(client, auth_headers, categories, create_tx):
    trip = _tag(client, auth_headers, name="Goa", start_date="2026-12-19", end_date="2026-12-30")
    cab = create_tx(auth_headers, categories["Transportation"]["id"], description="Airport cab", transaction_date="2026-12-19")
    rent = create_tx(auth_headers, categories["Housing"]["id"], description="Rent", transaction_date="2026-12-20")
    create_tx(auth_headers, categories["Food & Dining"]["id"], description="Before the trip", transaction_date="2026-12-18")
    create_tx(auth_headers, categories["Salary"]["id"], description="Salary", transaction_type="income",
              transaction_date="2026-12-20")

    cands = client.get(f"/api/tags/{trip['id']}/candidates", headers=auth_headers).json()
    by_desc = {c["transaction"]["description"]: c["suggested"] for c in cands["items"]}
    assert by_desc == {"Airport cab": True, "Rent": False}  # in the dates, expenses only; rent starts unticked

    resp = client.post(f"/api/tags/{trip['id']}/transactions", json={"add": [cab["id"], rent["id"]]}, headers=auth_headers)
    assert resp.json() == {"added": 2, "removed": 0, "transaction_count": 2}
    resp = client.post(f"/api/tags/{trip['id']}/transactions", json={"add": [cab["id"]], "remove": [rent["id"]]},
                       headers=auth_headers)
    assert resp.json() == {"added": 0, "removed": 1, "transaction_count": 1}
    assert client.get(f"/api/tags/{trip['id']}/candidates", headers=auth_headers).json()["items"][0]["transaction"]["id"] == rent["id"]


def test_candidates_need_a_trip(client, auth_headers):
    tag = _tag(client, auth_headers, name="plain")
    assert client.get(f"/api/tags/{tag['id']}/candidates", headers=auth_headers).status_code == 400


# --- quick add -----------------------------------------------------------------------------


def test_quick_add_reads_hashtags(client, auth_headers):
    goa = _tag(client, auth_headers, name="Goa trip")
    body = client.post("/api/ai/parse", json={"text": "paid 2000 for dinner at Fisherman's Wharf #goa-trip #Family"},
                       headers=auth_headers).json()
    assert body["amount"] == "2000.00"
    assert "#" not in body["description"] and "goa" not in body["description"].lower()
    assert body["tags"] == [{"id": goa["id"], "name": "Goa trip", "color": goa["color"]},
                            {"id": None, "name": "Family", "color": None}]


# --- assistant -----------------------------------------------------------------------------


def test_assistant_answers_trip_cost_from_the_tag(client, auth_headers, categories, create_tx):
    _goa_trip(client, auth_headers, categories, create_tx)
    body = _ask(client, auth_headers, "How much did my Goa trip cost?")
    reply = body["reply"]
    assert "INR 23,564.00" in reply  # includes the flight that never mentions Goa
    assert "4 expenses" in reply and "12 days" in reply
    assert "Travel INR 19,664.00" in reply
    assert "INR 16,436.00 under your INR 40,000.00 budget" in reply
    assert body["data_used"][0]["tool"] == "tag_summary"


def test_assistant_trip_breakdown_and_biggest_expenses(client, auth_headers, categories, create_tx):
    _goa_trip(client, auth_headers, categories, create_tx)
    reply = _ask(client, auth_headers, "What did I spend most on during the Goa trip?")["reply"]
    assert "- Travel: INR 19,664.00 (83.4%)" in reply
    reply = _ask(client, auth_headers, "What were my biggest expenses on the goa trip?")["reply"]
    assert reply.index("Flight tickets IndiGo") < reply.index("Hotel booking MakeMyTrip")


def test_assistant_compares_two_trips(client, auth_headers, categories, create_tx):
    _goa_trip(client, auth_headers, categories, create_tx)
    kerala = _tag(client, auth_headers, name="Kerala trip", start_date="2026-10-01", end_date="2026-10-05")
    create_tx(auth_headers, categories["Travel"]["id"], description="Train", amount="3564.00",
              transaction_date="2026-10-01", tag_ids=[kerala["id"]])
    reply = _ask(client, auth_headers, "Compare my Goa trip with my Kerala trip")["reply"]
    assert "INR 23,564.00" in reply and "INR 3,564.00" in reply
    assert "cost INR 20,000.00 more than" in reply


def test_assistant_plain_tag_and_empty_trip(client, auth_headers, categories, create_tx):
    wedding = _tag(client, auth_headers, name="wedding")
    create_tx(auth_headers, categories["Shopping"]["id"], amount="5000.00", tag_ids=[wedding["id"]])
    assert 'You spent INR 5,000.00 on "wedding"' in _ask(client, auth_headers, "How much did I spend on the wedding?")["reply"]

    _tag(client, auth_headers, name="Ladakh", start_date="2027-06-01", end_date="2027-06-10")
    reply = _ask(client, auth_headers, "How much did the Ladakh trip cost?")["reply"]
    assert "I didn't find any spending tagged Ladakh yet" in reply


def test_assistant_ignores_tags_named_like_categories_and_other_users_tags(
    client, auth_headers, other_headers, categories, create_tx
):
    # A tag called "travel" doesn't hijack questions about the Travel category.
    _tag(client, auth_headers, name="travel")
    create_tx(auth_headers, categories["Travel"]["id"], amount="700.00", transaction_date="2026-11-05")
    reply = _ask(client, auth_headers, "How much did I spend on travel in November 2026?")["reply"]
    assert "INR 700.00 on Travel" in reply

    # Bob's tags are invisible to Alice's assistant.
    _tag(client, other_headers, name="Goa trip")
    assert "tagged" not in _ask(client, auth_headers, "How much did my Goa trip cost?")["reply"]


def test_tag_words_inside_other_words_do_not_match(client, auth_headers, categories, create_tx):
    _tag(client, auth_headers, name="trip")
    # "MakeMyTrip" contains "trip" but isn't the word "trip".
    from app.db.session import SessionLocal
    from app.models import User
    from app.services.tag_service import find_tags_in_text

    with SessionLocal() as db:
        user = db.query(User).filter_by(email="alice@example.com").one()
        assert find_tags_in_text(db, user.id, "MakeMyTrip booking") == []
        assert [t.name for t in find_tags_in_text(db, user.id, "cost of my trip?")] == ["trip"]
