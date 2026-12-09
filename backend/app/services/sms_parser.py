"""Bank SMS / alert paste: "Rs.450 debited from A/c XX1234 on 06-12-26 to VPA swiggy@ybl" -> a card.

Plain rules, no AI model. Handles the common Indian bank formats (HDFC, ICICI, SBI, Axis, Kotak,
card spends, ATM withdrawals, NEFT/IMPS credits, salary). Several messages can be pasted at once.
Messages that aren't a completed transaction (OTP, "will be debited", payment requests, bill due
reminders, balance alerts) are ignored. The result is ``statement_import.Row`` objects, so the cards,
duplicate check and fixed Idempotency-Keys come from the same code as statement import.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal

from app.services.statement_import import Row, clean_narration, parse_amount, parse_date

# Used when the message doesn't name a merchant. Never learned from (see statement_import.rows_to_actions).
PLACEHOLDER_EXPENSE = "Card / bank payment"
PLACEHOLDER_INCOME = "Bank transfer"

_AMOUNT = re.compile(r"(?:rs\.?|inr|₹)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_AMOUNT_AFTER = re.compile(r"\b(?:debited|credited)\s+(?:by|with|for)\s+(?:rs\.?|inr|₹)?\s*([\d,]+(?:\.\d{1,2})?)", re.I)
_DEBIT = re.compile(r"\b(debited|spent|sent|paid|withdrawn|withdrawal|purchase|deducted|dr\.?)\b", re.I)
_CREDIT = re.compile(r"\b(credited\s+to\s+(?:your\s+)?(?:a/?c|acct|account)|(?:a/?c|acct|account)\s+\S+\s+(?:is\s+|has\s+been\s+)?credited"
                     r"|received|deposited|credited\s+with)\b", re.I)
_ACCOUNT = re.compile(r"\b(a/?c|acct|account|card|upi|vpa|bank|neft|imps|rtgs|atm)\b", re.I)
# Advance notices ("Rs.75 will be deducted on 04/12/26 for Apple Services mandate"): a transaction
# once that date has passed, nothing yet if it's still ahead.
_FUTURE = re.compile(r"\bwill\s+be\s+(debited|deducted|credited|charged|auto[- ]?debited)\b", re.I)
_IGNORE = re.compile(r"\b(otp|one[\s-]time\s+password|request(?:ed)?\s+(?:money|rs|inr)"
                     r"|has\s+requested|collect\s+request|mandate\s+(?:created|registered|set\s*up|cancel|revoked|request)"
                     r"|due\s+(?:on|date|by)|minimum\s+(?:amount\s+)?due"
                     r"|total\s+due|bill\s+(?:is\s+)?(?:generated|due)|available\s+(?:bal|balance|limit)\s+(?:is|:)\s|is\s+due"
                     r"|failed|declined|reversed\s+due)\b", re.I)

# Merchant / counterparty, first match wins.
_PARTY = [
    re.compile(r"\b(?:for|towards)\s+([A-Za-z][\w .&'-]{1,40}?)\s+(?:e-?mandate|mandate|auto[- ]?(?:debit|pay)|si\b|standing)", re.I),
    re.compile(r"\bvpa\s+([a-z0-9._-]+)@", re.I),
    re.compile(r"\b(?:trf|transfer(?:red)?)\s+to\s+([A-Za-z][\w .&'-]{1,40}?)(?=\s+(?:on|ref|refno|upi|via|avl|\d)|[.;,]|$)", re.I),
    re.compile(r";\s*([A-Za-z][\w .&'-]{1,40}?)\s+credited", re.I),
    re.compile(r"\bat\s+([A-Za-z0-9][\w .&'*-]{1,40}?)(?=\s+on\b|\s+ref|\s*\.\s|[;,]|\s+avl|$)", re.I),
    re.compile(r"\bto\s+(?!your\b|a/?c\b|acct\b|account\b)([A-Za-z][\w .&'-]{1,40}?)(?=\s+(?:on|ref|refno|upi|via|avl)\b|[.;,]|$)", re.I),
    re.compile(r"\bby\s+(?:neft|imps|rtgs|upi)?\s*(?:from\s+)?([A-Za-z][\w .&'-]{1,40}?)(?=\s+(?:on|ref|refno|avl)\b|[.;,]|$)", re.I),
    re.compile(r"\bfrom\s+(?!your\b|a/?c\b|acct\b|account\b|hdfc|icici|sbi|axis|kotak)([A-Za-z][\w .&'-]{1,40}?)(?=\s+(?:on|ref|refno|avl)\b|[.;,]|$)", re.I),
    re.compile(r"\binfo[:\s-]+([A-Za-z][\w .&/'-]{1,40}?)(?=[.;,]|\s+avl|$)", re.I),
]
_DATE_TOKEN = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}(?::\d{2}:\d{2}:\d{2})?|\d{1,2}[/-]\d{1,2}[/-]\d{2,4}|\d{1,2}[-\s]?[A-Za-z]{3}[-\s]?\d{2,4})\b")


def looks_like_bank_sms(text: str) -> bool:
    if text.strip().endswith("?") or re.match(r"\s*(how|what|when|why|which|did|do|does|can|is|am|show)\b", text, re.I):
        return False  # a question about spending, not a pasted message
    return bool((_DEBIT.search(text) or _CREDIT.search(text) or re.search(r"\bcredited\b", text, re.I))
                and (_AMOUNT.search(text) or _AMOUNT_AFTER.search(text)) and _ACCOUNT.search(text))


def _has_amount(text: str) -> bool:
    return bool(_AMOUNT.search(text) or _AMOUNT_AFTER.search(text))


def split_messages(text: str) -> list[str]:
    raw_blocks = [b.strip() for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    # One SMS copied with blank lines between its lines ("E-Mandate!", "Rs.75.00 will be...", "For Apple
    # Services mandate", "-HDFC Bank") must stay one message: a block only starts a new message when it
    # has an amount and the message so far already has one.
    blocks: list[str] = []
    for block in raw_blocks:
        if blocks and not (_has_amount(block) and _has_amount(blocks[-1])):
            blocks[-1] = blocks[-1] + "\n" + block
        else:
            blocks.append(block)
    out: list[str] = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        # One message per line when every line looks like its own message.
        if len(lines) > 1 and all(_AMOUNT.search(ln) or _AMOUNT_AFTER.search(ln) for ln in lines):
            out.extend(lines)
        else:
            out.append(" ".join(lines))
    return out


def _date(message: str, today: date) -> date:
    for token in _DATE_TOKEN.findall(message):
        token = token.split(":")[0] if re.match(r"\d{4}-\d{2}-\d{2}:", token) else token
        d = parse_date(token)
        if d is None:
            for fmt in ("%d%b%y", "%d%b%Y", "%d-%b-%y", "%d %b %y"):
                try:
                    d = datetime.strptime(token.replace(" ", "") if fmt.startswith("%d%b") else token, fmt).date()
                    break
                except ValueError:
                    continue
        if d is not None and d.year >= 2000:
            return d
    return today


def _party(message: str) -> str | None:
    for pattern in _PARTY:
        if m := pattern.search(message):
            name = m.group(1).strip(" .-*")
            if name and not re.fullmatch(r"[x*\d\s]+", name, re.I):
                return name
    return None


def _method(message: str) -> str | None:
    m = message.upper()
    if re.search(r"\bVPA\b|\bUPI\b|@[A-Z]", m):
        return "upi"
    if re.search(r"\bCREDIT\s+CARD\b", m):
        return "credit_card"
    if re.search(r"\bATM\b|\bCASH\s+WITHDRAW", m):
        return "cash"
    if re.search(r"\bCARD\b|\bPOS\b|\bDEBIT\s+CARD\b", m):
        return "debit_card"
    if re.search(r"\b(NEFT|IMPS|RTGS)\b", m):
        return "bank_transfer"
    return None


def parse_message(message: str, today: date) -> Row | None:
    if _IGNORE.search(message):
        return None
    m = _AMOUNT_AFTER.search(message) or _AMOUNT.search(message)
    if not m:
        return None
    amount = parse_amount(m.group(1))
    if amount is None or amount <= 0:
        return None
    is_debit = bool(_DEBIT.search(message))
    is_credit = bool(_CREDIT.search(message))
    if future := _FUTURE.search(message):
        if _date(message, today) > today:
            return None  # an upcoming auto-debit: nothing has been taken yet
        is_debit = future.group(1).lower() != "credited"
        is_credit = not is_debit
    if not is_debit and not is_credit:
        if not re.search(r"\bcredited\b", message, re.I):
            return None
        is_credit = True
    ttype = "expense" if is_debit else "income"  # ICICI "...debited...; SWIGGY credited" -> debit wins
    method = _method(message)
    party = _party(message)
    if method == "cash" and ttype == "expense":
        description = "ATM withdrawal"
    elif party:
        description = clean_narration(party)
    elif re.search(r"\bsalary\b", message, re.I):
        description = "Salary"
    else:
        description = PLACEHOLDER_INCOME if ttype == "income" else PLACEHOLDER_EXPENSE
    return Row(when=_date(message, today), narration=" ".join(message.split()), amount=Decimal(amount).quantize(Decimal("0.01")),
               ttype=ttype, description=description[:255], method=method)


def parse_bank_messages(text: str, today: date | None = None) -> tuple[list[Row], int]:
    """(transactions found, messages ignored) for pasted bank SMS / alerts."""
    today = today or date.today()
    rows, ignored = [], 0
    for message in split_messages(text)[:50]:
        row = parse_message(message, today)
        if row is None:
            ignored += 1
        else:
            rows.append(row)
    return rows, ignored
