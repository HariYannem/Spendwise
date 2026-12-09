"""Assistant attachments: a receipt or bill -> a card to confirm; same file never saved twice."""

import pytest

import app.services.ml.receipt_reader as receipt_reader
from tests.test_receipt_reader import make_pdf, make_receipt_photo

BILL = make_pdf(["BESCOM Electricity Bill", "Bill Date: 05/11/2026", "Energy charges 1,520.00", "Amount Due Rs 1,742.50"])


def attach(client, headers, content, name="bill.pdf", kind="application/pdf"):
    return client.post("/api/ai/chat/attachment", files={"file": (name, content, kind)}, headers=headers)


def test_pdf_bill_becomes_a_card_and_is_saved_only_on_confirm(client, auth_headers, categories):
    resp = attach(client, auth_headers, BILL)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["reply"].startswith("Here's what I read from your receipt")
    body = data["actions"][0]["body"]
    assert body["amount"] == "1742.50" and body["transaction_date"] == "2026-11-05"
    assert body["category_id"] == categories["Utilities"]["id"]
    assert body["notes"].startswith("From receipt: bill.pdf")
    assert data["data_used"][0]["tool"] == "receipt_reader"
    assert client.get("/api/transactions", headers=auth_headers).json()["total"] == 0  # nothing saved yet

    action = data["actions"][0]
    h = {**auth_headers, "Idempotency-Key": action["idempotency_key"]}
    assert client.post("/api/transactions", json=body, headers=h).status_code == 201
    assert client.post("/api/transactions", json=body, headers=h).status_code in (200, 201)  # double click
    assert client.get("/api/transactions", headers=auth_headers).json()["total"] == 1


def test_same_receipt_uploaded_again_is_recognised(client, auth_headers, categories):
    action = attach(client, auth_headers, BILL).json()["actions"][0]
    client.post("/api/transactions", json=action["body"],
                headers={**auth_headers, "Idempotency-Key": action["idempotency_key"]})
    again = attach(client, auth_headers, BILL).json()
    assert again["actions"] == [] and "already in SpendWise" in again["reply"]


def test_unreadable_receipt_explains_what_to_do(client, auth_headers):
    data = attach(client, auth_headers, make_pdf(["...", "--"])).json()
    assert data["actions"] == [] and "couldn't find the total" in data["reply"]


def test_photo_without_ocr_says_how_to_enable_it(client, auth_headers, monkeypatch):
    monkeypatch.setattr(receipt_reader, "tesseract_path", lambda: None)
    data = attach(client, auth_headers, make_receipt_photo(["Cafe", "Total 250.00"]), "r.png", "image/png").json()
    assert data["actions"] == [] and "Tesseract" in data["reply"]


def test_bad_files_are_rejected(client, auth_headers):
    assert attach(client, auth_headers, b"").status_code == 400
    assert attach(client, auth_headers, b"just some text", "notes.txt", "text/plain").status_code == 400
    assert attach(client, {}, BILL).status_code == 401



@pytest.mark.skipif(not receipt_reader.ocr_available(), reason="Tesseract OCR not installed")
def test_photo_receipt_becomes_a_card(client, auth_headers, categories):
    photo = make_receipt_photo(["FRESH MART SUPERMARKET", "Date: 15/11/2026", "Milk 60.00", "Bread 45.00",
                                "Grand Total Rs. 854.70", "Paid by UPI"])
    data = attach(client, auth_headers, photo, "receipt.png", "image/png").json()
    body = data["actions"][0]["body"]
    assert body["amount"] == "854.70" and body["transaction_date"] == "2026-11-15"
    assert "Fresh Mart" in body["description"] or "FRESH MART" in body["description"]
