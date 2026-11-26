"""SW-30: read bills and receipts with SpendWise's own parser - no outside AI service.

1. Get the text:
   - digital PDF bills: the text is already in the PDF (pypdf);
   - photos and scanned PDFs: Tesseract OCR (free, open-source, runs locally).
2. Our own rules find the total, date, merchant, currency and payment method.
3. The category comes from the user's own category model (see category_model.py).
"""

from __future__ import annotations

import io
import os
import re
import shutil
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from functools import lru_cache

from app.models.enums import PaymentMethod
from app.services.ml.entry_parser import MONTHS, MONTH_ALT, find_payment_method
from app.services.ai.validation import parse_amount, parse_date

MAX_PDF_PAGES = 5

# --- getting the text ------------------------------------------------------------------

TESSERACT_PATHS = [
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
    os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
]


class OCRUnavailableError(RuntimeError):
    pass


@lru_cache
def tesseract_path() -> str | None:
    found = os.environ.get("TESSERACT_CMD") or shutil.which("tesseract")
    if found:
        return found
    return next((p for p in TESSERACT_PATHS if os.path.exists(p)), None)


def ocr_available() -> bool:
    return tesseract_path() is not None


def _ocr_image(image) -> str:
    import pytesseract
    from PIL import ImageOps

    cmd = tesseract_path()
    if cmd is None:
        raise OCRUnavailableError("Reading photos needs Tesseract OCR. Install it with: winget install UB-Mannheim.TesseractOCR")
    pytesseract.pytesseract.tesseract_cmd = cmd
    img = ImageOps.exif_transpose(image).convert("L")
    if img.width < 1000:  # small photos OCR better when enlarged
        scale = 1000 / img.width
        img = img.resize((1000, int(img.height * scale)))
    img = ImageOps.autocontrast(img)
    return pytesseract.image_to_string(img, config="--psm 6")


def text_from_image(data: bytes) -> str:
    from PIL import Image

    return _ocr_image(Image.open(io.BytesIO(data)))


def text_from_pdf(data: bytes) -> tuple[str, bool]:
    """(text, used_ocr). Digital PDFs give their text directly; scanned ones are OCR'd page by page."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    pages = reader.pages[:MAX_PDF_PAGES]
    text = "\n".join((p.extract_text() or "") for p in pages)
    if len(re.sub(r"\s", "", text)) >= 20:
        return text, False
    from PIL import Image

    chunks = []
    for page in pages:
        for img in page.images:
            chunks.append(_ocr_image(Image.open(io.BytesIO(img.data))))
    return "\n".join(chunks), True


# --- understanding the text ------------------------------------------------------------

NUMBER = r"\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
NUMBER_RE = re.compile(rf"(?<![\d.])({NUMBER})(?![\d])")

# Strongest first. Lines containing these words carry the amount actually paid.
TOTAL_KEYWORDS: list[tuple[re.Pattern[str], int]] = [
    (re.compile(r"grand\s*total|net\s*(?:amount\s*)?payable|amount\s*payable|total\s*payable|net\s*payable", re.I), 100),
    (re.compile(r"amount\s*due|total\s*due|balance\s*due|bill\s*amount|invoice\s*(?:total|amount)|total\s*amount", re.I), 90),
    (re.compile(r"amount\s*paid|total\s*paid|you\s*paid|paid\s*amount|net\s*amount|to\s*pay", re.I), 80),
    (re.compile(r"\btotal\b", re.I), 60),
]
NOT_TOTAL = re.compile(
    r"sub\s*-?\s*total|total\s*(?:items?|qty|quantity|savings?|discount|tax|gst|cgst|sgst|vat|mrp)|"
    r"you\s*saved|savings|discount|tax\s*amount|round\s*off|change\s*due|tendered|cash\s*received",
    re.I,
)

DATE_PATTERNS = [
    re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b"),  # 2026-11-15
    re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{2,4})\b"),  # 15/11/2026, 15-11-26 (day first)
    re.compile(rf"\b(\d{{1,2}})(?!\d)(?:st|nd|rd|th)?[\s\-/.,]*({MONTH_ALT})[a-z]*[\s\-/.,']*(\d{{2,4}})\b", re.I),  # 15 Nov 2026
    re.compile(rf"\b({MONTH_ALT})[a-z]*[\s\-/.]*(\d{{1,2}})(?!\d)(?:st|nd|rd|th)?,?[\s\-/.']*(\d{{2,4}})\b", re.I),  # Nov 15, 2026
]

NOT_MERCHANT = re.compile(
    r"(?:tax\s*invoice|invoice|receipt|bill|gstin|gst|cin|pan|fssai|phone|ph|tel|mob|mobile|email|address|date|time|"
    r"cashier|table|order|thank|thanks|welcome|duplicate|original|copy|customer|account|units?|consumer|meter)|www\.|http|^\W*$",
    re.I,
)

CURRENCY_SIGNS = [("₹", "INR"), ("rs.", "INR"), ("rs ", "INR"), ("inr", "INR"), ("$", "USD"), ("usd", "USD"),
                  ("€", "EUR"), ("eur", "EUR"), ("£", "GBP"), ("gbp", "GBP"), ("aed", "AED"), ("sgd", "SGD")]


@dataclass
class ReceiptFields:
    merchant: str | None
    total: Decimal | None
    total_confident: bool
    transaction_date: date | None
    currency: str | None
    payment_method: PaymentMethod | None
    item_text: str
    warnings: list[str] = field(default_factory=list)


def _clean_lines(text: str) -> list[str]:
    return [" ".join(line.split()) for line in text.splitlines() if line.strip()]


def _amounts(line: str) -> list[Decimal]:
    out = []
    for raw in NUMBER_RE.findall(line):
        value = parse_amount(raw)
        if value is not None:
            out.append(value)
    return out


def find_total(lines: list[str]) -> tuple[Decimal | None, bool]:
    """(total, confident). Prefers labelled totals; falls back to the largest amount with paise."""
    best: tuple[int, int, Decimal] | None = None  # (score, line index, amount)
    for i, line in enumerate(lines):
        if NOT_TOTAL.search(line):
            continue
        for pattern, score in TOTAL_KEYWORDS:
            if pattern.search(line):
                nums = _amounts(line)
                if not nums and i + 1 < len(lines):  # amount on the next line
                    nums = _amounts(lines[i + 1])
                if nums:
                    candidate = (score, i, nums[-1])
                    # Higher score wins; for equal scores, the later line (totals come last).
                    if best is None or (candidate[0], candidate[1]) > (best[0], best[1]):
                        best = candidate
                break
    if best:
        return best[2], True
    with_paise = [a for line in lines for raw in NUMBER_RE.findall(line) if "." in raw and (a := parse_amount(raw))]
    if with_paise:
        return max(with_paise), False
    return None, False


def _year(raw: str) -> int:
    y = int(raw)
    return y + 2000 if y < 100 else y


SKIP_DATE_LINE = re.compile(r"(?:due|expiry|expires|valid|till|until|last\s*date|pay\s*by)", re.I)


def _month(name: str) -> int:
    name = name.lower()
    return MONTHS.get(name) or MONTHS[name[:3]]


def find_receipt_date(text: str, today: date) -> date | None:
    """The earliest valid date in the document, ignoring due/expiry dates."""
    candidates: list[tuple[int, date]] = []
    offset = 0
    for line in text.splitlines(keepends=True):
        if not SKIP_DATE_LINE.search(line):
            for i, pattern in enumerate(DATE_PATTERNS):
                for m in pattern.finditer(line):
                    try:
                        if i == 0:
                            d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                        elif i == 1:
                            d = date(_year(m.group(3)), int(m.group(2)), int(m.group(1)))
                        elif i == 2:
                            d = date(_year(m.group(3)), _month(m.group(2)), int(m.group(1)))
                        else:
                            d = date(_year(m.group(3)), _month(m.group(1)), int(m.group(2)))
                    except (ValueError, KeyError):
                        continue
                    checked = parse_date(d.isoformat())
                    if checked and checked <= today:
                        candidates.append((offset + m.start(), checked))
        offset += len(line)
    return min(candidates)[1] if candidates else None


def find_merchant(lines: list[str]) -> str | None:
    for line in lines[:8]:
        letters = sum(c.isalpha() for c in line)
        if letters < 3 or letters < len(line) * 0.5 or NOT_MERCHANT.search(line):
            continue
        name = re.sub(r"[^\w&'.\- ]", " ", line)
        name = " ".join(name.split())[:60]
        if name:
            return name.title() if name.isupper() or name.islower() else name
    return None


def find_currency(text: str) -> str | None:
    low = text.lower()
    for sign, code in CURRENCY_SIGNS:
        if sign in low:
            return code
    return None


def parse_receipt_text(text: str, today: date) -> ReceiptFields:
    lines = _clean_lines(text)
    total, confident = find_total(lines)
    when = find_receipt_date(text, today)
    method, _ = find_payment_method(text)
    warnings = []
    if total is None:
        warnings.append("Couldn't find the total. Please enter the amount.")
    elif not confident:
        warnings.append("Couldn't find a line marked Total, so the largest amount was used. Please check it.")
    if when is None:
        warnings.append("Couldn't find the date, so today's date is used.")
    # Item lines help the category model when the merchant name alone isn't enough.
    items = " ".join(l for l in lines[1:15] if not NOT_TOTAL.search(l) and sum(c.isalpha() for c in l) >= 3)
    return ReceiptFields(
        merchant=find_merchant(lines),
        total=total,
        total_confident=confident,
        transaction_date=when,
        currency=find_currency(text),
        payment_method=method,
        item_text=items[:400],
        warnings=warnings,
    )
