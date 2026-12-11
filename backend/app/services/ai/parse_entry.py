"""SW-22: natural-language transaction entry - with SpendWise's own parser and model.

"paid 450 for lunch at Swiggy yesterday on UPI" -> a pre-filled add-transaction form.

- Amount, date, income/expense and payment method: our own rules
  (app/services/ml/entry_parser.py). An ambiguous amount is left blank.
- Category: the user's history for the same description, else our own
  category model trained on their transactions.
- No date mentioned -> today. Nothing is saved; the user reviews the form.
- "#goa-trip" -> that tag is pre-selected (or offered as a new tag) and left out of the description.
"""

from __future__ import annotations

import re
from datetime import date

from sqlalchemy.orm import Session

from app.models.user import User
from app.schemas.ai import ParsedTag, ParsedTransaction
from app.schemas.tag import clean_tag_name
from app.schemas.category import CategoryRead
from app.services.ai.categorize import suggest_category
from app.services.ml.entry_parser import parse_entry
from app.services.tag_service import find_tag_by_name, tag_key

HASHTAG_RE = re.compile(r"(?<![\w&])#([\w&'-]{1,40})")
MAX_PARSED_TAGS = 5


def extract_tags(db: Session, user: User, text: str) -> tuple[str, list[ParsedTag]]:
    """Take #tags out of the text: (text without them, the tags found, existing ones matched by name)."""
    found: list[ParsedTag] = []
    seen: set[str] = set()
    for raw in HASHTAG_RE.findall(text):
        try:
            name = clean_tag_name(raw.strip("-'"))
        except ValueError:
            continue
        if tag_key(name) in seen or len(found) >= MAX_PARSED_TAGS:
            continue
        seen.add(tag_key(name))
        tag = find_tag_by_name(db, user.id, name)
        found.append(ParsedTag(id=tag.id, name=tag.name, color=tag.color) if tag else ParsedTag(name=name))
    return HASHTAG_RE.sub(" ", text), found


def parse_transaction(db: Session, user: User, text: str, today: date | None = None) -> ParsedTransaction:
    today = today or date.today()
    text, tags = extract_tags(db, user, text)
    entry = parse_entry(text, today)
    description = entry.description or " ".join(text.split())[:255]

    category, _, _ = suggest_category(
        db,
        user.id,
        description=description,
        transaction_type=entry.transaction_type.value,
        payment_method=entry.payment_method.value if entry.payment_method else None,
    )
    missing = [name for name, value in (("amount", entry.amount), ("category", category)) if value is None]
    return ParsedTransaction(
        transaction_type=entry.transaction_type,
        amount=entry.amount,
        description=description,
        transaction_date=entry.transaction_date or today,
        category=CategoryRead.model_validate(category) if category else None,
        payment_method=entry.payment_method,
        missing=missing,
        tags=tags,
    )
