"""Assistant attachments: a receipt or bill (photo or PDF) -> a transaction card to confirm.

Uses the existing receipt reader (``receipts.scan_receipt``): SpendWise's own PDF text reader and,
for photos, Tesseract OCR (free, offline) - or the optional AI_PROVIDER if one is set. The result
goes through the same card pipeline as statement import and bank SMS (``rows_to_actions``), so it
gets the duplicate check and a fixed Idempotency-Key: uploading the same receipt twice never saves
it twice. Nothing is saved until the user presses Confirm, and the file itself isn't stored.
"""

from __future__ import annotations

import hashlib
from datetime import date

from sqlalchemy.orm import Session

from app.models.user import User
from app.schemas.ai import ChatResponse, ToolCallSummary
from app.services.ai.client import AIRequestError, AIUnavailableError
from app.services.ai.receipts import InvalidReceiptError, scan_receipt
from app.services.statement_import import Row, rows_to_actions
from app.utils.money import money


def receipt_to_card(db: Session, user: User, data: bytes, filename: str, today: date | None = None) -> ChatResponse:
    """Raises InvalidReceiptError for empty, too-large or unsupported files."""
    today = today or date.today()
    try:
        scan = scan_receipt(db, user, data, today)
    except AIUnavailableError as exc:  # e.g. a photo but Tesseract OCR isn't installed
        return ChatResponse(reply=f"I couldn't read this file: {exc}", data_used=[])
    except AIRequestError as exc:
        return ChatResponse(reply=f"I couldn't read this receipt right now: {exc}", data_used=[])

    used = [ToolCallSummary(tool="receipt_reader", description=f"Read {filename}")]
    if not scan.readable or scan.amount is None:
        found = f" I could see it's from {scan.merchant}." if scan.merchant else ""
        return ChatResponse(
            reply=("I couldn't find the total on this receipt." + found +
                   " Try a clearer, straight-on photo, or type it, e.g. \"spent 450 at Swiggy yesterday\"."),
            data_used=used,
        )

    digest = hashlib.sha256(data).hexdigest()[:16]  # same file -> same card key -> never saved twice
    row = Row(
        when=scan.transaction_date or today,
        narration=f"{filename} ({digest}) {scan.merchant or ''}".strip(),
        amount=money(scan.amount),
        ttype=scan.transaction_type.value,
        description=(scan.merchant or "Receipt")[:255],
        method=scan.payment_method.value if scan.payment_method else None,
        category=scan.category.name if scan.category else None,
    )
    result = rows_to_actions(db, user, [row], "From receipt", today=today)

    notes = []
    if scan.transaction_date is None:
        notes.append("I couldn't find a date, so it's set to today.")
    if scan.message:
        notes.append(scan.message)
    if result.duplicates:
        return ChatResponse(
            reply="This receipt looks like it's already in SpendWise (same date and amount), so I didn't add it again.",
            data_used=used,
        )
    if not result.actions:
        return ChatResponse(reply="I read the receipt but couldn't prepare a transaction from it. " + " ".join(notes),
                            data_used=used)
    reply = "Here's what I read from your receipt. Check the details (Edit if anything's off), then press Confirm."
    if notes:
        reply += " " + " ".join(notes)
    return ChatResponse(reply=reply, data_used=used, actions=result.actions)
