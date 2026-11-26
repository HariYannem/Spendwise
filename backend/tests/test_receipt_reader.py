"""SW-30: SpendWise's own receipt reader (PDF text, Tesseract OCR, our parser and category model)."""

import io
from datetime import date

import pytest

from app.services.ml import receipt_reader
from app.services.ml.receipt_reader import find_receipt_date, find_total, parse_receipt_text

TODAY = date(2026, 11, 20)

SUPERMARKET = """FRESH MART SUPERMARKET
12 MG Road, Bengaluru 560001
GSTIN: 29ABCDE1234F1Z5
TAX INVOICE
Bill No: 4521   Date: 15/11/2026  18:42
Milk 1L            2   60.00   120.00
Basmati Rice 5kg            649.00
Sub Total                   814.00
CGST 2.5%                    20.35
Total Savings                 35.00
Grand Total        Rs.      854.70
Paid by UPI
Thank you, visit again!"""

ELECTRICITY = """BESCOM Bangalore Electricity Supply Company
Electricity Bill for the month of October 2026
Account ID 1234567890
Bill Date: Nov 5, 2026
Units consumed 245
Amount Due Rs 1,742.50
Due date 20 Nov 2026"""


def make_pdf(lines: list[str]) -> bytes:
    """A minimal one-page PDF with real text (like a digital bill)."""
    content = "BT /F1 12 Tf 50 750 Td 14 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


def make_receipt_photo(lines: list[str]) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    font = ImageFont.load_default(size=36)
    img = Image.new("RGB", (1100, 70 + 56 * len(lines)), "white")
    draw = ImageDraw.Draw(img)
    for i, line in enumerate(lines):
        draw.text((40, 30 + 56 * i), line, fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# --- parser ---------------------------------------------------------------------------


def test_supermarket_receipt():
    f = parse_receipt_text(SUPERMARKET, TODAY)
    assert f.merchant == "Fresh Mart Supermarket"
    assert str(f.total) == "854.70" and f.total_confident
    assert f.transaction_date == date(2026, 11, 15)
    assert f.currency == "INR"
    assert f.payment_method.value == "upi"
    assert f.warnings == []


def test_utility_bill_uses_bill_date_not_due_date():
    f = parse_receipt_text(ELECTRICITY, TODAY)
    assert f.merchant == "BESCOM Bangalore Electricity Supply Company"
    assert str(f.total) == "1742.50"
    assert f.transaction_date == date(2026, 11, 5)


def test_total_ignores_subtotal_tax_and_savings():
    lines = ["Sub Total 900.00", "GST 45.00", "Total Savings 50.00", "Net Payable 945.00", "Total items 3"]
    assert str(find_total(lines)[0]) == "945.00"
    assert str(find_total(["Total", "  1,299.00"])[0]) == "1299.00"  # amount on the next line


def test_falls_back_to_largest_amount_and_warns():
    f = parse_receipt_text("Corner Store\napples 40.00\nbananas 120.50", TODAY)
    assert str(f.total) == "120.50" and not f.total_confident
    assert any("largest amount" in w for w in f.warnings)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Date: 15/11/2026", date(2026, 11, 15)),
        ("02-Nov-2026", date(2026, 11, 2)),
        ("Order placed: 18 November 2026 9:15 PM", date(2026, 11, 18)),
        ("Bill Date: Nov 5, 2026", date(2026, 11, 5)),
        ("2026-11-03 10:22", date(2026, 11, 3)),
        ("month of October 2026", None),
        ("Valid till 31/12/2026", None),
        ("Date 25/12/2026", None),  # in the future
    ],
)
def test_dates(text, expected):
    assert find_receipt_date(text, TODAY) == expected


# --- upload end to end (our own reader is the default) ---------------------------------


def test_digital_pdf_bill_fills_the_form(client, auth_headers):
    pdf = make_pdf(["BESCOM Electricity Bill", "Bill Date: 05/11/2026", "Energy charges 1,520.00", "Amount Due Rs 1,742.50"])
    resp = client.post("/api/ai/receipt", files={"file": ("bill.pdf", pdf, "application/pdf")}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["readable"] is True
    assert body["amount"] == "1742.50"
    assert body["transaction_date"] == "2026-11-05"
    assert body["category"]["name"] == "Utilities"
    assert client.get("/api/transactions", headers=auth_headers).json()["total"] == 0  # nothing saved


def test_category_comes_from_the_users_own_history(client, auth_headers, categories, create_tx):
    create_tx(auth_headers, categories["Entertainment"]["id"], description="Fresh Mart Supermarket")
    pdf = make_pdf(["FRESH MART SUPERMARKET", "Date: 15/11/2026", "Grand Total Rs. 854.70"])
    body = client.post("/api/ai/receipt", files={"file": ("r.pdf", pdf, "application/pdf")}, headers=auth_headers).json()
    assert body["category"]["name"] == "Entertainment"


def test_unreadable_pdf(client, auth_headers):
    pdf = make_pdf(["...", "--"])
    body = client.post("/api/ai/receipt", files={"file": ("r.pdf", pdf, "application/pdf")}, headers=auth_headers).json()
    assert body["readable"] is False and "Couldn't read" in body["message"]


def test_photo_needs_tesseract(client, auth_headers, monkeypatch):
    monkeypatch.setattr(receipt_reader, "tesseract_path", lambda: None)
    photo = make_receipt_photo(["Cafe", "Total 250.00"])
    resp = client.post("/api/ai/receipt", files={"file": ("r.png", photo, "image/png")}, headers=auth_headers)
    assert resp.status_code == 503 and "Tesseract" in resp.json()["detail"]


@pytest.mark.skipif(not receipt_reader.ocr_available(), reason="Tesseract OCR isn't installed")
def test_photo_receipt_is_read_with_ocr(client, auth_headers):
    photo = make_receipt_photo(["CAFE COFFEE DAY", "Date: 02/11/2026", "Cappuccino 380.00", "Brownie 150.00",
                                "Net Payable 556.50", "Paid by UPI"])
    resp = client.post("/api/ai/receipt", files={"file": ("r.png", photo, "image/png")}, headers=auth_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["amount"] == "556.50"
    assert body["transaction_date"] == "2026-11-02"
    assert body["payment_method"] == "upi"
    assert body["category"]["name"] == "Food & Dining"
