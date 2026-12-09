"""Bank statement import: CSV -> cards to confirm, duplicates skipped, never saved twice."""

from decimal import Decimal

import pytest

from app.services.statement_import import clean_narration, parse_amount, parse_date, payment_method_from

# HDFC-style: account details above the table, separate withdrawal / deposit columns.
HDFC = b"""HDFC BANK Ltd.,,,,,,
Account No: XXXX1234,,,,,,
Statement From : 01/11/26 To : 30/11/26,,,,,,
Date,Narration,Chq./Ref.No.,Value Dt,Withdrawal Amt.,Deposit Amt.,Closing Balance
01/11/26,SALARY NOV ACME CORP,000123,01/11/26,,"85,000.00","1,20,000.00"
03/11/26,UPI/DR/401234567890/SWIGGY/YESB/swiggy@ybl/Payment,401234567890,03/11/26,450.00,,"1,19,550.00"
05/11/26,POS 4214XXXXXXXX1234 AMAZON PAY INDIA,000124,05/11/26,"2,999.00",,"1,16,551.00"
07/11/26,ATM WDL 7788 MG ROAD BANGALORE,000125,07/11/26,"5,000.00",,"1,11,551.00"
10/11/26,NEFT-HDFC0001234-ELECTRICITY BOARD,000126,10/11/26,"1,200.00",,"1,10,351.00"
,Closing balance,,,,,"1,10,351.00"
"""

# A single signed-amount column with a Dr/Cr marker.
SINGLE = b"""Txn Date;Description;Amount;Dr/Cr
2026-11-12;Netflix subscription;649.00;DR
2026-11-15;Refund from Myntra;1,299.00;CR
"""


def upload(client, headers, content, name="statement.csv"):
    return client.post("/api/imports/statement", files={"file": (name, content, "text/csv")}, headers=headers)


def confirm(client, headers, action):
    return client.post("/api/transactions", json=action["body"],
                       headers={**headers, "Idempotency-Key": action["idempotency_key"]})


def test_hdfc_style_statement_becomes_cards(client, auth_headers, categories):
    resp = upload(client, auth_headers, HDFC)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["rows_read"] == 5 and data["unreadable"] == 0
    by_desc = {a["body"]["description"]: a["body"] for a in data["actions"]}
    assert set(by_desc) == {"Salary Nov Acme Corp", "Swiggy", "Amazon", "Wdl Mg Road Bangalore", "Electricity Board"} \
        or {"Swiggy", "Electricity Board"} <= set(by_desc)
    swiggy = by_desc["Swiggy"]
    assert swiggy["amount"] == "450.00" and swiggy["transaction_type"] == "expense"
    assert swiggy["transaction_date"] == "2026-11-03" and swiggy["payment_method"] == "upi"
    assert "UPI/DR/401234567890/SWIGGY" in swiggy["notes"]
    salary = next(b for b in by_desc.values() if b["transaction_type"] == "income")
    assert salary["amount"] == "85000.00"
    assert by_desc["Electricity Board"]["payment_method"] == "bank_transfer"


def test_single_amount_column_with_dr_cr(client, auth_headers, categories):
    data = upload(client, auth_headers, SINGLE).json()
    kinds = {a["body"]["description"]: a["body"]["transaction_type"] for a in data["actions"]}
    assert kinds == {"Netflix Subscription": "expense", "Refund Myntra": "income"} or \
        sorted(kinds.values()) == ["expense", "income"]


def test_nothing_is_saved_until_confirmed_and_reimport_is_safe(client, auth_headers, categories):
    total = lambda: client.get("/api/transactions", headers=auth_headers).json()["total"]  # noqa: E731
    first = upload(client, auth_headers, HDFC).json()
    assert total() == 0
    for a in first["actions"]:
        assert confirm(client, auth_headers, a).status_code == 201
    assert total() == 5

    # Same file again: every row is now a duplicate, nothing new is proposed.
    again = upload(client, auth_headers, HDFC).json()
    assert again["actions"] == [] and len(again["duplicates"]) == 5

    # Even confirming the old cards again can't create copies (same Idempotency-Key per row).
    for a in first["actions"]:
        confirm(client, auth_headers, a)
    assert total() == 5


def test_rows_already_entered_by_hand_are_duplicates(client, auth_headers, categories, create_tx):
    create_tx(auth_headers, categories["Food & Dining"]["id"], amount="450.00", description="Swiggy lunch",
              transaction_date="2026-11-03")
    data = upload(client, auth_headers, HDFC).json()
    assert [d["amount"] for d in data["duplicates"]] == ["450.00"]
    assert len(data["actions"]) == 4


def test_files_without_a_table_are_rejected(client, auth_headers):
    resp = upload(client, auth_headers, b"hello,world\n1,2\n")
    assert resp.status_code == 400 and "header row" in resp.json()["detail"]
    assert upload(client, auth_headers, b"").status_code == 400


def test_requires_login(client):
    assert upload(client, {}, HDFC).status_code == 401


@pytest.mark.parametrize("narration, expected", [
    ("UPI/DR/401234567890/SWIGGY/YESB/swiggy@ybl/Payment", "Swiggy"),
    ("NEFT-HDFC0001234-ELECTRICITY BOARD", "Electricity Board"),
    ("POS 4214XXXXXXXX1234 AMAZON PAY INDIA", "Amazon"),
])
def test_clean_narration(narration, expected):
    assert clean_narration(narration) == expected


def test_parsers():
    assert str(parse_date("03/11/26")) == "2026-11-03"
    assert str(parse_date("15-Nov-2026")) == "2026-11-15"
    assert str(parse_date("2026-11-15 10:42:00")) == "2026-11-15"
    assert parse_amount("1,19,550.00") == Decimal("119550.00")
    assert parse_amount("649.00 Dr") == Decimal("649.00")
    assert parse_amount("(200.00)") == Decimal("-200.00")
    assert parse_amount("") is None
    assert payment_method_from("UPI/DR/123/X") == "upi"
    assert payment_method_from("ATM WDL 123") == "cash"
