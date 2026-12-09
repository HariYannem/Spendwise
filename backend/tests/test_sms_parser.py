"""Bank SMS paste: common Indian bank messages -> cards; non-transactions ignored; never saved twice."""

from datetime import date

import pytest

from app.services.sms_parser import looks_like_bank_sms, parse_bank_messages

TODAY = date(2026, 12, 7)


@pytest.mark.parametrize("sms, expected", [
    ("Rs.450.00 debited from A/c XX1234 on 06-12-26 to VPA swiggy@ybl (UPI Ref No 401234567890).",
     ("2026-12-06", "expense", "450.00", "Swiggy", "upi")),
    ("Sent Rs.450.00 From HDFC Bank A/C *1234 To ZOMATO LTD On 06/12/26 Ref 401234567891 Not You? Call 18002586161",
     ("2026-12-06", "expense", "450.00", "Zomato", None)),
    ("ICICI Bank Acct XX234 debited for Rs 1,299.00 on 05-Dec-26; MYNTRA credited. UPI:401234567892.",
     ("2026-12-05", "expense", "1299.00", "Myntra", "upi")),
    ("Dear UPI user A/C X1234 debited by 250.0 on date 04Dec26 trf to RAPIDO Refno 401234567893. -SBI",
     ("2026-12-04", "expense", "250.00", "Rapido", "upi")),
    ("Rs.2,999.00 spent on HDFC Bank Credit Card x1234 at AMAZON on 2026-12-05:10:42:11 Avl Lmt: Rs.97,001",
     ("2026-12-05", "expense", "2999.00", "Amazon", "credit_card")),
    ("Rs.5000 withdrawn at ATM on 03-12-26 from A/c XX1234. Avl Bal Rs 1,10,000",
     ("2026-12-03", "expense", "5000.00", "ATM withdrawal", "cash")),
    ("Your A/c XX1234 is credited with INR 85,000.00 on 01-12-26 by NEFT from ACME CORP. Info: SALARY DEC",
     ("2026-12-01", "income", "85000.00", "Acme Corp", "bank_transfer")),
    ("Rs 1,200.00 credited to your A/c XX1234 on 02-12-26 by IMPS from RAHUL SHARMA. Avl Bal Rs 1,11,200",
     ("2026-12-02", "income", "1200.00", "Rahul Sharma", "bank_transfer")),
])
def test_bank_formats(sms, expected):
    rows, ignored = parse_bank_messages(sms, TODAY)
    assert ignored == 0 and len(rows) == 1
    r = rows[0]
    assert (r.when.isoformat(), r.ttype, str(r.amount), r.description, r.method) == expected


@pytest.mark.parametrize("sms", [
    "123456 is your OTP for transaction of Rs.2,000 at AMAZON on your card. Do not share.",
    "Rs.649 will be debited from your A/c XX1234 on 10-12-26 for NETFLIX mandate.",
    "Your credit card bill of Rs 12,345 is due on 15-12-26. Pay via UPI.",
    "RAHUL has requested money Rs 500 from your UPI account. Ignore if not you.",
])
def test_non_transactions_are_ignored(sms):
    rows, _ = parse_bank_messages(sms, TODAY)
    assert rows == []


def test_questions_are_not_sms():
    assert not looks_like_bank_sms("How much was debited from my account last month, rs?")


def test_several_messages_at_once():
    text = ("Rs.450.00 debited from A/c XX1234 on 06-12-26 to VPA swiggy@ybl.\n"
            "Rs.250.00 debited from A/c XX1234 on 06-12-26 to VPA rapido@ybl.\n"
            "123456 is your OTP for Rs.10 on your card.")
    rows, ignored = parse_bank_messages(text, TODAY)
    assert [r.description for r in rows] == ["Swiggy", "Rapido"] and ignored == 1


def _chat(client, headers, text):
    resp = client.post("/api/ai/chat", json={"messages": [{"role": "user", "content": text}]}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_pasting_in_the_assistant_gives_cards_and_is_safe_twice(client, auth_headers, categories):
    sms = "Rs.450.00 debited from A/c XX1234 on 06-12-26 to VPA swiggy@ybl (UPI Ref No 401234567890)."
    data = _chat(client, auth_headers, sms)
    assert data["reply"].startswith("Found 1 transaction")
    action = data["actions"][0]
    assert action["body"]["description"] == "Swiggy" and action["body"]["payment_method"] == "upi"
    assert action["body"]["notes"].startswith("From bank SMS: Rs.450.00 debited")
    h = {**auth_headers, "Idempotency-Key": action["idempotency_key"]}
    assert client.post("/api/transactions", json=action["body"], headers=h).status_code == 201

    again = _chat(client, auth_headers, sms)  # same SMS pasted again: already in SpendWise
    assert again["actions"] == [] and "already in SpendWise" in again["reply"]


def test_otp_pasted_in_the_assistant_adds_nothing(client, auth_headers, categories):
    data = _chat(client, auth_headers, "Rs.649 will be debited from your A/c XX1234 on 10-12-26 for NETFLIX mandate.")
    assert data["actions"] == [] and "nothing to add" in data["reply"]


MANDATE = """E-Mandate!

Rs.75.00 will be deducted on 04/12/26, 00:00:00

For Apple Services mandate

UMN 00472b2a456043d4abcf846aa06643bf@ybl

Maintain Balance

-HDFC Bank"""


def test_mandate_sms_with_blank_lines_is_one_transaction():
    rows, ignored = parse_bank_messages(MANDATE, TODAY)
    assert ignored == 0 and len(rows) == 1
    assert (rows[0].when.isoformat(), str(rows[0].amount), rows[0].description) == ("2026-12-04", "75.00", "Apple Services")


def test_mandate_not_yet_deducted_is_skipped():
    rows, _ = parse_bank_messages(MANDATE, date(2026, 12, 1))
    assert rows == []


def test_two_mandate_notices_pasted_together():
    two = MANDATE + "\n\n" + MANDATE.replace("75.00", "80.00").replace("04/12/26", "05/12/26")
    rows, ignored = parse_bank_messages(two, TODAY)
    assert [str(r.amount) for r in rows] == ["75.00", "80.00"] and ignored == 0


def test_your_latest_category_correction_wins(client, auth_headers, categories, create_tx):
    subs, transport = categories["Subscriptions"]["id"], categories["Transportation"]["id"]
    create_tx(auth_headers, transport, amount="99.00", description="Apple Services", transaction_date="2026-12-05")
    older = create_tx(auth_headers, transport, amount="75.00", description="Apple Services", transaction_date="2026-12-04")
    # The user fixes the older-dated one; that correction is the latest thing they did, so it wins.
    client.patch(f"/api/transactions/{older['id']}", json={"category_id": subs}, headers=auth_headers)
    action = _chat(client, auth_headers, MANDATE.replace("75.00", "80.00").replace("04/12/26", "06/12/26"))["actions"][0]
    assert action["body"]["category_id"] == subs


def test_placeholder_descriptions_are_never_learned_from(client, auth_headers, categories, create_tx):
    create_tx(auth_headers, categories["Transportation"]["id"], amount="5500.00", description="Card / bank payment",
              transaction_date="2026-12-06")
    action = _chat(client, auth_headers, "Rs.120.00 debited from A/c XX1234 on 06-12-26. -HDFC Bank")["actions"][0]
    assert action["body"]["description"] == "Card / bank payment"
    assert action["body"]["category_id"] == categories["Other Expense"]["id"]
