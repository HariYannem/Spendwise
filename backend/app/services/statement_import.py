"""Bank statement import: a CSV (or text PDF) statement -> transaction cards to confirm.

Nothing is saved here. Each readable row becomes a ``ProposedAction`` card (the same cards as the
assistant), which the user confirms one by one or with "Confirm all". Saving goes through the normal
POST /transactions, so validation, ownership and budget alerts all apply.

Per row:
  - date, amount, debit (expense) or credit (income), read from the bank's columns;
  - a clean description from the bank's narration ("UPI/DR/4012.../SWIGGY/YESB/..." -> "Swiggy");
    the full narration is kept in the notes;
  - payment method from the narration (UPI, NEFT/IMPS -> bank transfer, POS -> card, ATM -> cash);
  - category from the user's own category model (SpendWise's, no AI), else Other;
  - rows that match a transaction already in SpendWise (same date, amount and type) are listed as
    duplicates and not proposed;
  - each row gets a fixed Idempotency-Key, so importing the same file twice never saves a row twice.

Plain rules, instant, free. Rows the rules can't read are counted and reported.
"""

from __future__ import annotations

import csv
import io
import re
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.ai import ProposedAction
from app.services.ai.actions import find_category, propose_transaction
from app.services.ai.categorize import suggest_category
from app.services.ai.chat import ToolInputError

MAX_BYTES = 2 * 1024 * 1024
# Descriptions used when the bank gave no merchant name: never learned from or matched on.
PLACEHOLDERS = frozenset({"card / bank payment", "bank transfer", "bank transaction", "receipt"})
MAX_ROWS = 1000
ID_NAMESPACE = uuid.UUID("6f1d3c2a-9b7e-4c55-8a10-5e2d7f9b3c41")

DATE_FORMATS = ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d-%m-%y", "%Y-%m-%d", "%d %b %Y", "%d-%b-%Y",
                "%d-%b-%y", "%d %b %y", "%d.%m.%Y", "%d.%m.%y", "%d %B %Y", "%b %d, %Y", "%Y/%m/%d")


class StatementError(ValueError):
    pass


@dataclass
class Row:
    when: date
    narration: str
    amount: Decimal
    ttype: str  # "expense" or "income"
    description: str | None = None  # already cleaned (e.g. from a bank SMS); else from the narration
    method: str | None = None  # payment method if already known
    category: str | None = None  # category name if already chosen (e.g. by the receipt reader)


@dataclass
class ImportResult:
    rows_read: int
    actions: list[ProposedAction]
    duplicates: list[dict]
    unreadable: int


# --- reading ---------------------------------------------------------------------------------


def parse_date(text: str) -> date | None:
    text = " ".join(str(text).replace(",", ", ").split()).strip().rstrip(",")
    text = re.sub(r"\s+\d{1,2}:\d{2}(:\d{2})?.*$", "", text)  # drop a time
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def parse_amount(text: str) -> Decimal | None:
    t = str(text or "").strip().upper().replace(",", "").replace("₹", "").replace("INR", "").replace("RS.", "").strip()
    if not t or t in {"-", "NA", "N/A", "0", "0.00"}:
        return None
    neg = t.startswith("-") or (t.startswith("(") and t.endswith(")"))
    t = t.strip("()-+ ")
    t = re.sub(r"\s*(DR|CR)\.?$", "", t)
    try:
        value = Decimal(t)
    except InvalidOperation:
        return None
    return -value if neg else value


_HEADERS = {
    "date": ("txn date", "transaction date", "tran date", "date", "value date", "posting date"),
    "narration": ("narration", "description", "particulars", "details", "remarks", "transaction details", "merchant"),
    "debit": ("withdrawal", "debit", "dr amount", "paid out", "money out", "withdrawals"),
    "credit": ("deposit", "credit", "cr amount", "paid in", "money in", "deposits"),
    "amount": ("amount", "transaction amount", "amt"),
    "drcr": ("dr/cr", "cr/dr", "dr / cr", "type", "debit/credit", "txn type"),
}


def _find(header: list[str], key: str) -> int | None:
    cells = [h.strip().lower() for h in header]
    for name in _HEADERS[key]:  # preference order: first name wins
        for i, c in enumerate(cells):
            loose = name in c if key not in ("amount", "drcr") else re.match(rf"{re.escape(name)}\b", c) is not None
            if c == name or loose:
                if key == "date" and "value" in c and name != "value date":
                    continue
                return i
    return None


def read_csv(data: bytes) -> tuple[list[Row], int]:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    lines = list(csv.reader(io.StringIO(text), dialect))

    # Banks put account details above the table: find the header row.
    start = None
    for i, line in enumerate(lines[:60]):
        if _find(line, "date") is not None and (_find(line, "debit") is not None or _find(line, "amount") is not None):
            start = i
            break
    if start is None:
        raise StatementError("Couldn't find the columns. The file needs a header row with a date and an amount "
                             "(or withdrawal/deposit) column.")
    header = lines[start]
    col = {k: _find(header, k) for k in _HEADERS}
    if col["narration"] is None:
        col["narration"] = next((i for i in range(len(header)) if i not in col.values()), None)

    rows: list[Row] = []
    unreadable = 0
    for line in lines[start + 1:]:
        if not any(c.strip() for c in line):
            continue
        cell = lambda k: line[col[k]] if col[k] is not None and col[k] < len(line) else ""  # noqa: E731
        when = parse_date(cell("date"))
        if when is None:
            # Footer lines ("Closing balance", totals) have no date: skip quietly unless they look like a row.
            joined = " ".join(line).lower()
            if any(parse_amount(c) for c in line) and not re.search(r"balance|total|summary|opening|closing", joined):
                unreadable += 1
            continue
        debit, credit = parse_amount(cell("debit")), parse_amount(cell("credit"))
        if debit is None and credit is None:
            amount = parse_amount(cell("amount"))
            if amount is None:
                unreadable += 1
                continue
            marker = cell("drcr").strip().upper()
            raw_amount = cell("amount").upper()
            is_credit = marker.startswith("CR") or "CR" in raw_amount[-3:] or (not marker and amount > 0 and "DR" not in raw_amount and _income_hint(cell("narration")))
            if marker.startswith("DR") or amount < 0:
                is_credit = False
            row = Row(when, cell("narration"), abs(amount), "income" if is_credit else "expense")
        elif debit is not None and debit != 0:
            row = Row(when, cell("narration"), abs(debit), "expense")
        else:
            row = Row(when, cell("narration"), abs(credit), "income")
        if row.amount > 0:
            rows.append(row)
        if len(rows) > MAX_ROWS:
            raise StatementError(f"That statement has more than {MAX_ROWS} rows. Split it into smaller files.")
    return rows, unreadable


def _income_hint(narration: str) -> bool:
    return bool(re.search(r"\b(salary|sal|refund|reversal|interest|credited|cashback|dividend)\b", narration, re.I))


_PDF_LINE = re.compile(r"^(?P<date>\d{1,2}[/\-. ](?:\d{1,2}|[A-Za-z]{3})[/\-. ]\d{2,4})\s+(?P<rest>.+?)\s+"
                       r"(?P<a1>-?[\d,]+\.\d{2})(?:\s*(?:Dr|Cr|DR|CR))?(?:\s+(?P<a2>-?[\d,]+\.\d{2})(?:\s*(?:Dr|Cr|DR|CR))?)?\s*$")


def read_pdf(data: bytes) -> tuple[list[Row], int]:
    """Best effort for text PDFs: lines that start with a date and end with an amount (and a balance)."""
    from pypdf import PdfReader

    try:
        reader = PdfReader(io.BytesIO(data))
        text = "\n".join(page.extract_text() or "" for page in reader.pages[:50])
    except Exception as exc:  # noqa: BLE001 - any broken PDF
        raise StatementError("Couldn't open this PDF. Try the CSV download from your bank instead.") from exc
    rows, unreadable, balance = [], 0, None
    for line in text.splitlines():
        m = _PDF_LINE.match(line.strip())
        if not m:
            continue
        when = parse_date(m["date"])
        a1 = parse_amount(m["a1"])
        if when is None or a1 is None:
            unreadable += 1
            continue
        new_balance = parse_amount(m["a2"]) if m["a2"] else None
        if new_balance is not None and balance is not None:
            ttype = "income" if new_balance > balance else "expense"
        else:
            ttype = "income" if re.search(r"\bCr\b", line, re.I) or _income_hint(m["rest"]) else "expense"
        balance = new_balance if new_balance is not None else balance
        rows.append(Row(when, m["rest"], abs(a1), ttype))
    if not rows:
        raise StatementError("Couldn't read any transactions from this PDF. Scanned PDFs aren't supported; "
                             "use the CSV download from your bank instead.")
    return rows, unreadable


# --- cleaning --------------------------------------------------------------------------------

_NOISE = frozenset("""upi dr cr neft imps rtgs pos atm nach ecs ach mmt inb ib net banking payment pay paid transfer
trf txn tran ref no to from by via mob mobile ybl okaxis okhdfcbank oksbi okicici paytm axl ibl apl yesb hdfc icic sbin
utib kkbk barb punb cnrb idib ubin ioba pymt purchase debit credit card visa mastercard rupay india ltd pvt limited
private the and for of payu razorpay billdesk ccavenue collect request""".split())


def clean_narration(narration: str) -> str:
    """'UPI/DR/401234567890/SWIGGY/YESB/swiggy@ybl/Payment' -> 'Swiggy'."""
    if re.search(r"\bATM\b|\bCASH\s*WDL\b|\bNWD\b", narration, re.I):
        return "ATM withdrawal"
    parts =re.split(r"[/|\\*:]+|\s-\s|_", narration)
    words: list[str] = []
    for part in parts:
        part = part.strip()
        if not part or "@" in part or re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", part.upper()):
            continue  # VPAs and IFSC codes
        kept = [w for w in re.findall(r"[A-Za-z][A-Za-z&'.]+", part)
                if w.lower().strip(".") not in _NOISE and not re.fullmatch(r"x+\d*", w.lower())]
        if kept:
            words.extend(kept)
        if len(words) >= 3:
            break
    name = " ".join(words[:4]).strip(" .")
    return name.title() if name else " ".join(narration.split())[:60] or "Bank transaction"


def payment_method_from(narration: str) -> str | None:
    n = narration.upper()
    if re.search(r"\bUPI\b", n):
        return "upi"
    if re.search(r"\b(NEFT|IMPS|RTGS|NACH|ECS|ACH)\b", n):
        return "bank_transfer"
    if re.search(r"\bATM\b|\bCASH\s*WDL\b|\bNWD\b", n):
        return "cash"
    if re.search(r"\b(POS|CARD|VISA|MASTERCARD|RUPAY)\b", n):
        return "debit_card"
    return None


# --- proposals -------------------------------------------------------------------------------


def import_statement(db: Session, user: User, data: bytes, filename: str, today: date | None = None) -> ImportResult:
    today = today or date.today()
    if not data:
        raise StatementError("The file is empty.")
    if len(data) > MAX_BYTES:
        raise StatementError("The file is too large. The limit is 2 MB.")
    is_pdf = data[:5] == b"%PDF-" or filename.lower().endswith(".pdf")
    rows, unreadable = read_pdf(data) if is_pdf else read_csv(data)
    return rows_to_actions(db, user, rows, f"Imported from {filename}", unreadable, today)


def rows_to_actions(db: Session, user: User, rows: list[Row], source: str, unreadable: int = 0,
                    today: date | None = None) -> ImportResult:
    """Cards for new rows: skip ones already in SpendWise, pick categories, give each a fixed key.
    Shared by statement import and bank SMS paste."""
    today = today or date.today()

    # What's already in SpendWise in the statement's date range, to skip duplicates.
    existing: Counter = Counter()
    if rows:
        lo, hi = min(r.when for r in rows), max(r.when for r in rows)
        for d, amt, t in db.execute(select(Transaction.transaction_date, Transaction.amount, Transaction.transaction_type)
                                    .where(Transaction.user_id == user.id, Transaction.transaction_date >= lo,
                                           Transaction.transaction_date <= hi)).all():
            existing[(d, Decimal(amt).quantize(Decimal("0.01")), t)] += 1

    actions: list[ProposedAction] = []
    duplicates: list[dict] = []
    seen: Counter = Counter()
    for row in rows:
        amount = row.amount.quantize(Decimal("0.01"))
        key = (row.when, amount, row.ttype)
        description = row.description or clean_narration(row.narration)
        if existing[key] > 0:
            existing[key] -= 1
            duplicates.append({"date": row.when.isoformat(), "description": description, "amount": str(amount),
                               "transaction_type": row.ttype})
            continue
        if row.when > today:
            unreadable += 1
            continue
        method = row.method or payment_method_from(row.narration)
        category = None
        if row.category:
            try:
                category = find_category(db, user.id, row.category, row.ttype)
            except ToolInputError:
                category = None
        if category is None and description.lower() not in PLACEHOLDERS:
            category, _, _ = suggest_category(db, user.id, description=description, transaction_type=row.ttype,
                                              payment_method=method)
        # A placeholder like "Card / bank payment" says nothing about what was bought, so it's never
        # matched against history (that's how unrelated payments got one another's category): Other.
        try:
            name = category.name if category else find_category(
                db, user.id, "Other Expense" if row.ttype == "expense" else "Other Income", row.ttype).name
        except ToolInputError:
            unreadable += 1
            continue
        seen[(key, row.narration)] += 1
        id_source = f"{user.id}|{row.when}|{amount}|{row.ttype}|{row.narration}|{seen[(key, row.narration)]}"
        try:
            actions.append(propose_transaction(db, user, {
                "transaction_type": row.ttype, "amount": str(amount), "description": description,
                "category": name, "date": row.when.isoformat(), "payment_method": method,
                "notes": f"{source}: {' '.join(row.narration.split())}",
                "idempotency_key": str(uuid.uuid5(ID_NAMESPACE, id_source)),
            }, today))
        except ToolInputError:
            unreadable += 1
    return ImportResult(rows_read=len(rows), actions=actions, duplicates=duplicates, unreadable=unreadable)
