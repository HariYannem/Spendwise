"""SW-14 / SW-23: SpendWise's own assistant - no outside AI.

1. An intent classifier (our naive Bayes, trained on example questions below)
   works out what kind of question it is.
2. Rules pull out the period ("last month", "October", "last 3 months") and the
   category or merchant ("food", "Swiggy").
3. The answer is built from the existing services for the logged-in user only,
   and lists the data used. It's read-only.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.category import Category
from app.models.tag import Tag
from app.models.transaction import Transaction
from app.models.user import User
from app.schemas.ai import ChatResponse, ToolCallSummary
from app.services.ai.chat import ChatTools
from app.services.ai.guide_answer import answer_from_guide
from app.services.category_service import accessible_categories_filter
from app.services.forecast_service import build_forecast
from app.services.ml.advice import affordability, build_advice, next_month_plan, recurring_payments, round_up
from app.services.ml.entry_parser import MONTHS, find_amount
from app.services.ml.naive_bayes import NaiveBayes
from app.services.ml.seed_examples import SEED_EXAMPLES
from app.services.ml.text import words
from app.services.tag_service import build_summary, find_tags_in_text, tag_key
from app.services.user_guide import is_how_to
from app.utils.dates import add_months, first_day_of_month, month_range
from app.utils.money import ZERO, money

MIN_INTENT_PROBABILITY = 0.35

INTENT_EXAMPLES: dict[str, list[str]] = {
    "spending": [
        "how much did i spend", "how much have i spent this month", "how much did i spend on food last month",
        "total spending in october", "what did i spend on travel", "my expenses this month", "how much money went on shopping",
        "spending on uber", "how much on swiggy", "total expenses", "what are my expenses", "spent on groceries",
        "how much do i spend on rent", "cost of transport last month", "how much did i spend yesterday",
        "what did i spend today", "how much did i spend last week", "what did i buy last week", "what did i pay for rent",
    ],
    "save_tips": [
        "where can i cut down costs", "how can i save more next month", "how do i reduce my expenses", "any tips to save money",
        "what should i spend less on", "where can i save", "how to cut costs", "help me save money", "how can i spend less",
        "suggest ways to save", "where am i overspending", "why is my spending so high", "how do i save more",
        "where can i cut back", "what can i cut", "reduce spending next month", "save for next month", "money saving tips",
        "what expenses can i reduce", "plan to save more",
    ],
    "spending_check": [
        "am i spending too much on food", "is my spending normal", "is my shopping too high", "am i overspending on travel",
        "is this a lot for food", "is my food spending normal", "do i spend too much", "is my spending high this month",
        "am i spending more than usual", "is entertainment spending too much",
    ],
    "afford": [
        "can i afford a phone", "can i afford a 10000 phone", "can i buy a laptop this month", "do i have enough money for a trip",
        "is it ok to spend 5000", "can i afford it", "should i buy a new tv", "can i spend 20000 on a holiday",
        "will i have money for a purchase", "afford",
    ],
    "left": [
        "how much money do i have left", "how much is left this month", "what is left after expenses", "how much can i still spend",
        "money remaining this month", "how much do i have left to spend", "balance left", "remaining money",
    ],
    "summary": [
        "give me a summary of this month", "summary", "overview of my finances", "how am i doing this month",
        "how is my month going", "monthly summary", "summarise my spending", "quick overview", "how are my finances",
    ],
    "subscriptions": [
        "which subscriptions do i have", "my subscriptions", "recurring payments", "what do i pay every month",
        "list my subscriptions", "monthly bills", "regular payments", "how much do subscriptions cost", "netflix spotify subscriptions",
    ],
    "income": [
        "how much did i earn", "what was my income", "how much salary did i get", "total income last month",
        "how much money came in", "income this month", "how much did i receive", "earnings in october",
        "how much freelance income", "money received",
    ],
    "top_categories": [
        "where does my money go", "what do i spend the most on", "top spending categories", "biggest categories",
        "which category did i spend most", "breakdown of my spending", "spending by category", "category wise expenses",
        "where am i spending", "highest spending category", "what is my biggest spending category",
    ],
    "largest": [
        "biggest expenses", "largest transactions", "most expensive purchase", "top expenses this month",
        "what were my biggest purchases", "largest payments", "highest expense", "big ticket purchases",
    ],
    "budgets": [
        "am i on track with my budgets", "budget status", "am i over budget", "how are my budgets",
        "which budgets are over", "how much budget is left", "remaining budget", "budget for food",
        "did i exceed my budget", "budgets this month",
    ],
    "goals": [
        "how are my savings goals", "savings goal progress", "how long until i reach my goal", "goal status",
        "how close am i to my goals", "when will i reach my savings goal", "my goals", "how much have i saved for my goals",
    ],
    "compare": [
        "compare with last month", "did i spend more than last month", "spending vs last month", "which category grew the most",
        "how does this month compare", "am i spending more or less", "change from last month", "month over month",
        "did my food spending go up", "increase compared to previous month",
    ],
    "savings": [
        "how much did i save", "what is my savings rate", "net savings", "savings rate this month",
        "income minus expenses", "did i save money this month", "my net balance", "how much have i saved this month",
    ],
    "count": [
        "how many transactions", "number of transactions", "how many times did i order food", "how many purchases",
        "count of expenses", "how many payments did i make",
    ],
    "forecast": [
        "will i go over budget", "projected spending", "how much will i spend this month", "forecast",
        "end of month spending", "predict my expenses", "estimated spending by month end", "what will i spend",
    ],
    "help": [
        "hi", "hello", "hey", "help", "what can you do", "what can i ask", "good morning", "thanks", "thank you",
    ],
    "modify": [
        "add a transaction", "delete this transaction", "edit my budget", "change category", "create a goal",
        "remove an expense", "update my salary", "add 500 for lunch", "set a budget", "record an expense",
    ],
}

HELP_TEXT = (
    "I can answer questions about your own data, for example:\n"
    "- Where can I cut down costs next month?\n"
    "- How much did I spend on food last month?\n"
    "- Am I spending too much on shopping?\n"
    "- Can I afford a ₹15,000 phone?\n"
    "- How much do I have left this month?\n"
    "- Which subscriptions do I have?\n"
    "- Am I on track with my budgets?\n\n"
    "I can also explain how to use SpendWise from the user guide, for example:\n"
    "- How do I copy budgets to next month?\n"
    "- How do I export my transactions?"
)

FOLLOW_UPS: dict[str, list[str]] = {
    "save_tips": ["Which subscriptions do I have?", "Am I on track with my budgets?"],
    "spending_check": ["Where can I cut down costs?", "Did I spend more than last month?"],
    "afford": ["How much do I have left this month?", "Where can I cut down costs?"],
    "left": ["Can I afford a ₹10,000 purchase?", "Where can I cut down costs?"],
    "summary": ["Where can I cut down costs?", "What were my biggest expenses?"],
    "spending": ["Is that more than usual?", "Where can I cut down costs?"],
    "top_categories": ["Where can I cut down costs?", "Did I spend more than last month?"],
    "compare": ["Where can I cut down costs?", "What do I spend the most on?"],
    "budgets": ["Where can I cut down costs?", "How much will I spend this month?"],
    "subscriptions": ["Where can I cut down costs?", "How much do I have left this month?"],
    "largest": ["Where can I cut down costs?", "Which subscriptions do I have?"],
    "savings": ["Where can I save more next month?", "How are my savings goals doing?"],
    "goals": ["Where can I save more next month?", "How much do I have left this month?"],
    "forecast": ["Where can I cut down costs?", "Am I on track with my budgets?"],
}

INTENT_WORD_RE = re.compile(r"[a-z]+")
INTENT_STOPWORDS = frozenset("a an the i my me is it to of in on for do did does am are be was this that".split())


def intent_features(question: str) -> list[str]:
    """Words and word pairs. Unlike category features, keeps verbs like 'spend', 'save' and 'cut'."""
    toks = [w for w in INTENT_WORD_RE.findall(question.lower()) if w not in INTENT_STOPWORDS]
    return [f"w:{w}" for w in toks] + [f"b:{a}_{b}" for a, b in zip(toks, toks[1:])]


_intent_model = NaiveBayes(alpha=0.3).fit(
    (intent_features(q), intent, 1.0) for intent, qs in INTENT_EXAMPLES.items() for q in qs
)


GREETING_RE = re.compile(
    r"^\s*(hi|hello|hey|hiya|help|thanks|thank you|thank u|ok|okay|good (morning|afternoon|evening))[\s!.,]*(there|assistant)?[\s!.]*$",
    re.I,
)


def classify_intent(question: str) -> tuple[str | None, float]:
    if GREETING_RE.match(question):
        return "help", 1.0
    ranked = _intent_model.predict(intent_features(question))
    if not ranked:
        return None, 0.0
    intent, prob = ranked[0]
    return (intent, prob) if prob >= MIN_INTENT_PROBABILITY else (None, prob)


# --- slots ---------------------------------------------------------------------------


@dataclass
class Period:
    start: date
    end: date  # inclusive
    label: str
    month: date | None = None  # set when the period is exactly one calendar month

    @property
    def months_back(self) -> "Period":
        """The same-length period immediately before this one."""
        if self.month:
            prev = add_months(self.month, -1)
            return month_period(prev)
        length = (self.end - self.start).days + 1
        end = self.start - timedelta(days=1)
        return Period(end - timedelta(days=length - 1), end, f"the {length} days before")


def month_period(m: date) -> Period:
    start, end = month_range(m)
    return Period(start, end - timedelta(days=1), m.strftime("%B %Y"), month=start)


def find_period(question: str, today: date) -> Period:
    q = question.lower()
    current = first_day_of_month(today)
    if re.search(r"\blast month\b|\bprevious month\b|\bpast month\b", q):
        return month_period(add_months(current, -1))
    if m := re.search(r"\b(?:last|past|previous)\s+(\d{1,2})\s+months?\b", q):
        n = max(1, min(24, int(m.group(1))))
        start = add_months(current, -(n - 1))
        return Period(start, today, f"the last {n} months ({start:%b %Y} to {today:%b %Y})")
    if m := re.search(r"\b(?:last|past)\s+(\d{1,3})\s+days?\b", q):
        n = max(1, min(366, int(m.group(1))))
        return Period(today - timedelta(days=n - 1), today, f"the last {n} days")
    if re.search(r"\bthis week\b", q):
        start = today - timedelta(days=today.weekday())
        return Period(start, today, "this week")
    if re.search(r"\blast week\b", q):
        start = today - timedelta(days=today.weekday() + 7)
        return Period(start, start + timedelta(days=6), "last week")
    if re.search(r"\byesterday\b", q):
        d = today - timedelta(days=1)
        return Period(d, d, f"yesterday ({d:%d %b %Y})")
    if re.search(r"\btoday\b", q):
        return Period(today, today, f"today ({today:%d %b %Y})")
    if re.search(r"\bthis year\b", q):
        return Period(date(today.year, 1, 1), today, f"{today.year} so far")
    if re.search(r"\blast year\b", q):
        y = today.year - 1
        return Period(date(y, 1, 1), date(y, 12, 31), str(y))
    for name, num in sorted(MONTHS.items(), key=lambda kv: -len(kv[0])):
        if m := re.search(rf"\b{name}\b(?:\s+(\d{{4}}))?", q):
            if name == "may" and not re.search(r"\bin may\b|\bmay\s+\d{4}\b|\bfor may\b|\bduring may\b", q):
                continue  # "may" is usually the verb
            year = int(m.group(1)) if m.group(1) else (today.year if num <= today.month else today.year - 1)
            return month_period(date(year, num, 1))
    return month_period(current)


GENERIC_WORDS = {"other", "expense", "income", "personal", "care"}


def find_category_or_merchant(db: Session, user_id: uuid.UUID, question: str) -> tuple[Category | None, str | None]:
    """A category mentioned by name ("food" -> Food & Dining), else a merchant/keyword to search for."""
    qwords = set(words(question))
    categories = db.scalars(select(Category).where(accessible_categories_filter(user_id))).all()
    best, best_score = None, 0
    for c in categories:
        if c.name.lower() in question.lower():
            return c, None
        name_words = {w for w in words(c.name) if w not in GENERIC_WORDS and len(w) >= 3}
        score = len(name_words & qwords)
        if score > best_score:
            best, best_score = c, score
    if best is not None:
        return best, None
    for w in words(question):
        if w in _MERCHANT_WORDS:
            return None, w
    return None, None


# Words that are general finance talk, not a merchant or item to search for.
NOT_MERCHANT = frozenset(
    """money month monthly left total cost costs save saving savings tips spend spending expenses expense
    recurring regular every next last budget budgets bill bills payment payments income salary interest gift
    refund sales other lottery prize reimbursement deposit membership subscription""".split()
)
_MERCHANT_WORDS = {
    w for phrases in SEED_EXAMPLES.values() for p in phrases for w in words(p) if len(w) >= 4 and w not in NOT_MERCHANT
}


# Questions about these don't change because a tag is mentioned ("set a budget for the Goa trip"
# is still about budgets), so they keep their usual answers.
TAG_SKIP_INTENTS = frozenset({"modify", "budgets", "goals", "afford", "subscriptions", "forecast", "left", "save_tips"})
_COMPARE_RE = re.compile(r"\bcompare|\bvs\.?\b|\bversus\b|\bbetween\b|\bor\b|\bmore than\b", re.I)
_BREAKDOWN_RE = re.compile(r"\bmost\b|\bbreak ?down\b|\bcategor|\bwhere did\b|\bsplit\b", re.I)


def find_tags(db: Session, user_id: uuid.UUID, question: str) -> list[Tag]:
    """Tags named in the question. A tag that's also a category name ("Food") is left to the category."""
    category_keys = {tag_key(n) for n in db.scalars(select(Category.name).where(accessible_categories_filter(user_id)))}
    return [t for t in find_tags_in_text(db, user_id, question) if tag_key(t.name) not in category_keys]


# --- answers -------------------------------------------------------------------------


class Assistant:
    def __init__(self, db: Session, user: User, today: date) -> None:
        self.db, self.user, self.today = db, user, today
        self.tools = ChatTools(db, user)
        self.used: list[ToolCallSummary] = []

    def fmt(self, value: Decimal | str) -> str:
        return f"{self.user.preferred_currency} {money(Decimal(str(value))):,.2f}"

    def _search(self, period: Period, **filters) -> dict:
        args = {"start_date": period.start.isoformat(), "end_date": period.end.isoformat(), **filters}
        data, summary = self.tools.search_transactions(args)
        self.used.append(ToolCallSummary(tool="search_transactions", description=summary))
        return data

    def _breakdown(self, period: Period, ttype: str) -> list[tuple[str, Decimal]]:
        rows = self.db.execute(
            select(Category.name, func.sum(Transaction.amount))
            .join(Category, Transaction.category_id == Category.id)
            .where(
                Transaction.user_id == self.user.id,
                Transaction.transaction_type == ttype,
                Transaction.transaction_date >= period.start,
                Transaction.transaction_date <= period.end,
            )
            .group_by(Category.name)
            .order_by(func.sum(Transaction.amount).desc())
        ).all()
        self.used.append(ToolCallSummary(tool="category_breakdown", description=f"{ttype.capitalize()} by category, {period.label}"))
        return [(n, money(t)) for n, t in rows]

    @staticmethod
    def _filters(category: Category | None, keyword: str | None) -> dict:
        if category:
            return {"category": category.name}
        if keyword:
            return {"text": keyword}
        return {}

    @staticmethod
    def _what(category: Category | None, keyword: str | None) -> str:
        if category:
            return f" on {category.name}"
        if keyword:
            return f' on "{keyword}"'
        return ""

    def spending(self, q: str, period: Period, category, keyword) -> str:
        data = self._search(period, transaction_type="expense", **self._filters(category, keyword))
        n = data["matching_count"]
        if n == 0:
            return f"I didn't find any spending{self._what(category, keyword)} for {period.label}."
        reply = f"You spent {self.fmt(data['total_expense'])}{self._what(category, keyword)} in {period.label} ({n} transaction{'s' if n != 1 else ''})."
        if not category and not keyword:
            top = self._breakdown(period, "expense")[:3]
            if top:
                reply += "\nTop categories: " + ", ".join(f"{name} {self.fmt(total)}" for name, total in top) + "."
        return reply

    def income(self, q: str, period: Period, category, keyword) -> str:
        if category and category.transaction_type != "income":
            category = None
        data = self._search(period, transaction_type="income", **self._filters(category, None))
        if data["matching_count"] == 0:
            return f"I didn't find any income{self._what(category, None)} for {period.label}."
        return f"Your income{self._what(category, None)} in {period.label} was {self.fmt(data['total_income'])}."

    def top_categories(self, q: str, period: Period, category, keyword) -> str:
        rows = self._breakdown(period, "expense")
        if not rows:
            return f"I didn't find any spending for {period.label}."
        total = sum((t for _, t in rows), ZERO)
        lines = [f"Where your money went in {period.label} (total {self.fmt(total)}):"]
        for name, t in rows[:5]:
            share = (t / total * 100).quantize(Decimal("0.1")) if total else Decimal("0")
            lines.append(f"- {name}: {self.fmt(t)} ({share}%)")
        return "\n".join(lines)

    def largest(self, q: str, period: Period, category, keyword) -> str:
        data = self._search(period, transaction_type="expense", limit=5, **self._filters(category, keyword))
        if not data["transactions"]:
            return f"I didn't find any spending{self._what(category, keyword)} for {period.label}."
        lines = [f"Your biggest expenses{self._what(category, keyword)} in {period.label}:"]
        for tx in data["transactions"]:
            lines.append(f"- {tx['description']} ({tx['category']}, {date.fromisoformat(tx['date']):%d %b}): {self.fmt(tx['amount'])}")
        return "\n".join(lines)

    def budgets(self, q: str, period: Period, category, keyword) -> str:
        month = period.month or first_day_of_month(self.today)
        data, summary = self.tools.get_budgets({"month": month.strftime("%Y-%m")})
        self.used.append(ToolCallSummary(tool="get_budgets", description=summary))
        budgets = data["budgets"]
        if category:
            budgets = [b for b in budgets if b["category"] == category.name]
        if not budgets:
            return f"You don't have {'a budget for ' + category.name if category else 'any budgets'} for {month:%B %Y}. You can set them on the Budgets page."
        over = [b for b in budgets if b["status"] == "over budget"]
        near = [b for b in budgets if b["status"] == "near limit"]
        lines = [f"Budgets for {month:%B %Y}:"]
        for b in budgets:
            lines.append(f"- {b['category']}: {self.fmt(b['spent'])} of {self.fmt(b['limit'])} ({b['percent_used']}%, {b['status']})")
        if not category:
            if over:
                lines.append(f"{len(over)} over budget: " + ", ".join(b["category"] for b in over) + ".")
            elif near:
                lines.append(f"{len(near)} near the limit: " + ", ".join(b["category"] for b in near) + ".")
            else:
                lines.append("All on track.")
        return "\n".join(lines)

    def goals(self, q: str, period: Period, category, keyword) -> str:
        data, summary = self.tools.get_savings_goals({})
        self.used.append(ToolCallSummary(tool="get_savings_goals", description=summary))
        if not data["goals"]:
            return "You don't have any savings goals yet. You can add one on the Savings Goals page."
        forecast = {g.name: g for g in build_forecast(self.db, self.user, first_day_of_month(self.today), self.today).goals}
        lines = ["Your savings goals:"]
        for g in data["goals"]:
            line = f"- {g['name']}: {self.fmt(g['saved'])} of {self.fmt(g['target'])} ({g['progress_percent']}%)"
            if g["status"] == "completed":
                line += ", completed"
            elif (f := forecast.get(g["name"])) and f.projected_completion:
                line += f", likely reached around {f.projected_completion:%b %Y} at your current pace (estimate)"
            elif g["monthly_needed"]:
                line += f", needs {self.fmt(g['monthly_needed'])} a month to hit the target date"
            lines.append(line)
        return "\n".join(lines)

    def compare(self, q: str, period: Period, category, keyword) -> str:
        before = period.months_back
        filters = self._filters(category, keyword)
        now = self._search(period, transaction_type="expense", **filters)
        prev = self._search(before, transaction_type="expense", **filters)
        a, b = Decimal(now["total_expense"]), Decimal(prev["total_expense"])
        what = self._what(category, keyword)
        if b == 0:
            return f"You spent {self.fmt(a)}{what} in {period.label}, and nothing in {before.label}, so there's nothing to compare."
        change = ((a - b) / b * 100).quantize(Decimal("0.1"))
        direction = "more" if a > b else "less"
        reply = (
            f"You spent {self.fmt(a)}{what} in {period.label} vs {self.fmt(b)} in {before.label}: "
            f"{self.fmt(abs(a - b))} {direction} ({change:+}%)."
        )
        if not category and not keyword:
            now_by = dict(self._breakdown(period, "expense"))
            prev_by = dict(self._breakdown(before, "expense"))
            diffs = sorted(((n, now_by.get(n, ZERO) - prev_by.get(n, ZERO)) for n in set(now_by) | set(prev_by)), key=lambda kv: -kv[1])
            if diffs and diffs[0][1] > 0:
                reply += f"\nThe biggest increase was {diffs[0][0]} (+{self.fmt(diffs[0][1])})."
        return reply

    def savings(self, q: str, period: Period, category, keyword) -> str:
        data = self._search(period)
        income, expense = Decimal(data["total_income"]), Decimal(data["total_expense"])
        if income == 0 and expense == 0:
            return f"I didn't find any transactions for {period.label}."
        net = income - expense
        reply = f"In {period.label}: income {self.fmt(income)}, spending {self.fmt(expense)}, net {self.fmt(net)}."
        if income > 0:
            reply += f" Savings rate: {(net / income * 100).quantize(Decimal('0.1'))}%."
        return reply

    def count(self, q: str, period: Period, category, keyword) -> str:
        ttype = "income" if re.search(r"\bincome|salar|received|earn", q.lower()) else "expense"
        data = self._search(period, transaction_type=ttype, **self._filters(category, keyword))
        n = data["matching_count"]
        return f"You have {n} {ttype} transaction{'s' if n != 1 else ''}{self._what(category, keyword)} in {period.label}."

    def forecast(self, q: str, period: Period, category, keyword) -> str:
        f = build_forecast(self.db, self.user, first_day_of_month(self.today), self.today)
        self.used.append(ToolCallSummary(tool="forecast", description=f"Month-end forecast for {self.today:%B %Y} (estimate)"))
        if not f.available:
            return f.reason or "A forecast isn't available yet."
        reply = (
            f"So far this month you've spent {self.fmt(f.spent_so_far)} (day {f.elapsed_days} of {f.days_in_month}). "
            f"At your usual pace you'll spend about {self.fmt(f.projected_expense)} by month end (estimate)."
        )
        if f.budget_warnings:
            reply += "\nLikely to go over budget: " + ", ".join(f"{w.name} ({self.fmt(w.projected)} vs {self.fmt(w.budget)})" for w in f.budget_warnings) + "."
        return reply

    def answer(self, question: str) -> ChatResponse:
        intent, _ = classify_intent(question)
        # "How do I...?" about using the app is answered from the user guide (RAG); questions about
        # money go to the user's data. Unrecognised questions get one more try against the guide.
        how_to = is_how_to(question)
        # A question naming one of the user's tags or trips ("How much did my Goa trip cost?") is
        # answered from the transactions with that tag, whatever their dates or descriptions say.
        if not how_to and intent not in TAG_SKIP_INTENTS:
            tags = find_tags(self.db, self.user.id, question)
            if tags:
                return self._tag_answer(question, intent, tags)
        if how_to or intent is None:
            guide = answer_from_guide(question, strict=not how_to)
            if guide.found:
                return ChatResponse(reply=guide.answer, data_used=[], sources=guide.sources)
        if intent is None or intent == "help":
            return ChatResponse(reply=HELP_TEXT, data_used=[])
        if intent == "modify":
            reply = (
                "I can prepare a new transaction, budget or savings-goal deposit for you to confirm. Say what and "
                'how much, for example "add 450 for Swiggy yesterday", "set my food budget to 8000" or '
                '"put 2000 in my Goa trip goal". I can\'t edit or delete existing entries; use the '
                "Transactions, Budgets or Savings Goals pages for that."
            )
            guide = answer_from_guide(f"how do I {question}", use_ai=False)
            if guide.found:  # show how to do it yourself
                return ChatResponse(reply=f"{reply}\n\n{guide.answer}", data_used=[], sources=guide.sources)
            return ChatResponse(reply=reply, data_used=[])
        period = find_period(question, self.today)
        category, keyword = find_category_or_merchant(self.db, self.user.id, question)
        reply = getattr(self, intent)(question, period, category, keyword)
        follow = [f for f in FOLLOW_UPS.get(intent, []) if f.lower().rstrip("?") not in question.lower()]
        if follow:
            reply += "\n\nYou could also ask: " + " · ".join(follow[:2])
        return ChatResponse(reply=reply, data_used=self.used)

    # --- tags and trips -----------------------------------------------------------------

    @staticmethod
    def _tag_label(tag: Tag) -> str:
        if tag.is_trip and "trip" not in tag_key(tag.name).split():
            return f"your {tag.name} trip"
        return f"your {tag.name}" if tag.is_trip else f'"{tag.name}"'

    def _tag_summary(self, tag: Tag):
        summary = build_summary(self.db, self.user.id, tag)
        when = f", {tag.start_date:%d %b %Y} to {tag.end_date:%d %b %Y}" if tag.is_trip else ""
        self.used.append(ToolCallSummary(tool="tag_summary", description=f'Transactions tagged "{tag.name}"{when}'))
        return summary

    def _tag_answer(self, question: str, intent: str | None, tags: list[Tag]) -> ChatResponse:
        if len(tags) >= 2 and _COMPARE_RE.search(question):
            return ChatResponse(reply=self._compare_tags(tags[:2]), data_used=self.used)
        tag = tags[0]
        label = self._tag_label(tag)
        s = self._tag_summary(tag)
        if s.expense_count == 0:
            reply = f"I didn't find any spending tagged {tag.name} yet."
            if tag.is_trip:
                reply += " Open Tags & Trips and use \"Add transactions from trip dates\" to tag what you spent."
            else:
                reply += " Add the tag to transactions from the add or edit form on the Transactions page."
            return ChatResponse(reply=reply, data_used=self.used)

        if intent == "largest":
            lines = [f"The biggest expenses on {label}:"]
            lines += [f"- {t.description} ({t.category.name}, {t.transaction_date:%d %b}): {self.fmt(t.amount)}"
                      for t in s.top_expenses]
        elif intent == "count":
            lines = [f"{label[0].upper()}{label[1:]} has {s.expense_count} expense{'s' if s.expense_count != 1 else ''} "
                     f"adding up to {self.fmt(s.total_spent)}."]
        elif intent == "top_categories" or _BREAKDOWN_RE.search(question):
            lines = [f"Where the money went on {label} (total {self.fmt(s.total_spent)}):"]
            lines += [f"- {c.name}: {self.fmt(c.amount)} ({c.percent}%)" for c in s.by_category[:6]]
        else:
            if tag.is_trip:
                when = f"{tag.start_date:%d %b} to {tag.end_date:%d %b %Y}, {s.days} day{'s' if s.days != 1 else ''}"
                lines = [f"{label[0].upper()}{label[1:]} cost {self.fmt(s.total_spent)} across {s.expense_count} "
                         f"expense{'s' if s.expense_count != 1 else ''} ({when}, about {self.fmt(s.per_day)} a day)."]
            else:
                lines = [f"You spent {self.fmt(s.total_spent)} on {label} ({s.expense_count} "
                         f"expense{'s' if s.expense_count != 1 else ''}, {s.tag.first_date:%d %b %Y} to {s.tag.last_date:%d %b %Y})."]
            if s.by_category:
                lines.append("By category: " + ", ".join(f"{c.name} {self.fmt(c.amount)}" for c in s.by_category[:4]) + ".")
            if s.budget_remaining is not None and tag.budget is not None:
                if s.budget_remaining >= 0:
                    lines.append(f"That's {self.fmt(s.budget_remaining)} under your {self.fmt(tag.budget)} budget ({s.budget_percent}% used).")
                else:
                    lines.append(f"That's {self.fmt(-s.budget_remaining)} over your {self.fmt(tag.budget)} budget ({s.budget_percent}% used).")
        follow = [f"What did I spend most on during {label}?", f"What were the biggest expenses on {label}?"]
        follow = [f for f in follow if f.lower().rstrip("?") not in question.lower()]
        reply = "\n".join(lines) + "\n\nYou could also ask: " + " · ".join(follow[:2])
        return ChatResponse(reply=reply, data_used=self.used)

    def _compare_tags(self, tags: list[Tag]) -> str:
        a, b = (self._tag_summary(t) for t in tags)
        la, lb = (self._tag_label(t) for t in tags)
        lines = [f"{la[0].upper()}{la[1:]}: {self.fmt(a.total_spent)} ({a.expense_count} expenses"
                 + (f", about {self.fmt(a.per_day)} a day" if a.days else "") + ").",
                 f"{lb[0].upper()}{lb[1:]}: {self.fmt(b.total_spent)} ({b.expense_count} expenses"
                 + (f", about {self.fmt(b.per_day)} a day" if b.days else "") + ")."]
        if a.total_spent != b.total_spent:
            more, less, diff = (la, lb, a.total_spent - b.total_spent) if a.total_spent > b.total_spent else (lb, la, b.total_spent - a.total_spent)
            lines.append(f"{more[0].upper()}{more[1:]} cost {self.fmt(diff)} more than {less}.")
        else:
            lines.append("They cost the same.")
        return "\n".join(lines)

    # --- SW-28: advice ------------------------------------------------------------------

    def _advice(self):
        advice = build_advice(self.db, self.user, self.today)
        self.used.append(ToolCallSummary(
            tool="advice",
            description=f"Spending by category for {advice.month_label} compared with your recent months, budgets and repeat purchases",
        ))
        return advice

    def save_tips(self, q: str, period: Period, category, keyword) -> str:
        advice = self._advice()
        if not advice.categories:
            return "I don't see any spending yet, so there's nothing to cut back on. Add a few transactions and ask again."
        if not advice.tips:
            return (
                "Your spending looks steady: nothing is running above your usual and no budgets are over. "
                "To save more, try setting budgets for your biggest categories (Budgets → Suggest budgets)."
            )
        lines = [f"Here's where you could save about {self.fmt(advice.total_saving)} next month:"]
        lines += [f"{i}. {t.text}" for i, t in enumerate(advice.tips, start=1)]
        plan = next_month_plan(advice)
        if plan:
            lines.append("\nSuggested limits for next month: " + ", ".join(f"{n} {self.fmt(a)}" for n, a in plan) + ".")
            lines.append("You can set these on the Budgets page (Suggest budgets).")
        if not advice.has_history:
            lines.append("These are based on this month only; tips get more personal once you have a few months of data.")
        return "\n".join(lines)

    def spending_check(self, q: str, period: Period, category, keyword) -> str:
        advice = self._advice()
        if category is None:
            total_now = sum((c.this_month for c in advice.categories), ZERO)
            with_usual = [c for c in advice.categories if c.usual is not None]
            if with_usual and not any(c.usual for c in with_usual):
                with_usual = []
            if not with_usual:
                return f"You're at {self.fmt(total_now)} this month. I need at least one earlier month of data to tell you whether that's normal for you."
            usual_total = sum((c.usual for c in with_usual), ZERO)
            above = [c for c in with_usual if c.usual and c.this_month > c.usual * Decimal("1.2")]
            verdict = "higher than" if total_now > usual_total * Decimal("1.1") else "lower than" if total_now < usual_total * Decimal("0.9") else "about the same as"
            reply = f"This month is {verdict} usual: {self.fmt(total_now)} vs your usual {self.fmt(usual_total)} a month."
            if above:
                reply += "\nRunning above usual: " + ", ".join(f"{c.name} ({self.fmt(c.this_month)} vs {self.fmt(c.usual)})" for c in above) + "."
            return reply
        pic = next((c for c in advice.categories if c.name == category.name), None)
        if pic is None or pic.this_month == 0:
            return f"You haven't spent anything on {category.name} this month."
        total = sum((c.this_month for c in advice.categories), ZERO)
        share = (pic.this_month / total * 100).quantize(Decimal("1")) if total else Decimal("0")
        heading = f"{self.fmt(pic.so_far)} so far" + (f", heading for {self.fmt(pic.this_month)}" if pic.this_month > pic.so_far else "")
        if pic.usual is None:
            return (f"{category.name} is {heading} this month, {share}% of your spending. "
                    "I need an earlier month of data to say whether that's high for you.")
        if pic.usual == 0:
            return (f"{category.name} is new this month: {heading}, and nothing in your previous months. "
                    f"It's {share}% of your spending.")
        if pic.this_month > pic.usual * Decimal("1.2"):
            verdict = f"Yes, it's higher than usual: {heading} vs your usual {self.fmt(pic.usual)} a month."
            tip = next((t for t in advice.tips if t.category == category.name), None)
            if tip:
                verdict += f"\n{tip.text}"
        elif pic.this_month < pic.usual * Decimal("0.8"):
            verdict = f"No, it's lower than usual: {heading} vs your usual {self.fmt(pic.usual)}. Nice work."
        else:
            verdict = f"It's normal for you: {heading} vs your usual {self.fmt(pic.usual)} a month."
        return f"{verdict}\n{category.name} is {share}% of your spending this month."

    def afford(self, q: str, period: Period, category, keyword) -> str:
        price, _ = find_amount(q)
        if price is None:
            return 'Tell me the price, for example "Can I afford a ₹15,000 phone?", and I\'ll check it against this month.'
        a = affordability(self.db, self.user, self.today, price)
        self.used.append(ToolCallSummary(tool="affordability", description=f"Income, spending and expected spending for {self.today:%B %Y}"))
        if a["income"] == 0:
            return "I can't see any income yet, so I can't tell what's left over. Add your income and ask again."
        left = a["left"]
        est = " (estimate)" if a["estimate"] else ""
        basis = (f"Based on {a['income_source']} of {self.fmt(a['income'])} and expected spending of "
                 f"{self.fmt(a['expected'])} this month{est}, you'd have about {self.fmt(left)} left.")
        if price <= left * Decimal("0.5"):
            return f"Yes, comfortably. {basis} After spending {self.fmt(price)} you'd still have {self.fmt(left - price)}."
        if price <= left:
            return f"Yes, but it's tight. {basis} After {self.fmt(price)} you'd have {self.fmt(left - price)} for the rest of the month."
        short = price - max(left, ZERO)
        return (f"Not comfortably this month. {basis} You'd be {self.fmt(short)} short. "
                f"Saving {self.fmt(round_up(short / 2))} a month would cover it in 2 months.")

    def left(self, q: str, period: Period, category, keyword) -> str:
        a = affordability(self.db, self.user, self.today, Decimal("0"))
        self.used.append(ToolCallSummary(tool="affordability", description=f"Income and spending for {self.today:%B %Y}"))
        if a["income"] == 0:
            return f"You've spent {self.fmt(a['spent'])} this month, and I can't see any income yet."
        now = a["income"] - a["spent"]
        reply = f"You have {self.fmt(now)} left this month ({self.fmt(a['income'])} income minus {self.fmt(a['spent'])} spent)."
        if a["estimate"] and a["expected"] > a["spent"]:
            reply += f" With your usual spending for the remaining {a['days_left']} days, expect about {self.fmt(a['left'])} at month end (estimate)."
        return reply

    def summary(self, q: str, period: Period, category, keyword) -> str:
        data = self._search(period)
        income, expense = Decimal(data["total_income"]), Decimal(data["total_expense"])
        if income == 0 and expense == 0:
            return f"Nothing recorded for {period.label} yet."
        lines = [f"{period.label}: {self.fmt(income)} in, {self.fmt(expense)} out, {self.fmt(income - expense)} saved."]
        top = self._breakdown(period, "expense")[:1]
        if top:
            lines.append(f"Biggest spend: {top[0][0]} ({self.fmt(top[0][1])}).")
        if period.month == first_day_of_month(self.today):
            budgets, _ = self.tools.get_budgets({"month": period.month.strftime("%Y-%m")})
            over = [b["category"] for b in budgets["budgets"] if b["status"] == "over budget"]
            if over:
                lines.append("Over budget: " + ", ".join(over) + ".")
            advice = build_advice(self.db, self.user, self.today)
            if advice.tips:
                lines.append(f"Top tip: {advice.tips[0].text}")
        return "\n".join(lines)

    def subscriptions(self, q: str, period: Period, category, keyword) -> str:
        items = recurring_payments(self.db, self.user.id, self.today)
        self.used.append(ToolCallSummary(tool="recurring", description="Repeating payments and subscriptions in the last 4 months"))
        if not items:
            return ("I didn't find any subscriptions or repeating payments in the last 4 months. "
                    "Payments show up here once the same one appears in two different months.")
        total = sum((amt for _, _, amt, _ in items), ZERO)
        lines = [f"Repeating payments I found (about {self.fmt(total)} a month):"]
        for desc, cat, amt, months in items[:8]:
            seen = f"seen in {months} months" if months > 1 else "this month"
            lines.append(f"- {desc} ({cat}): {self.fmt(amt)}, {seen}")
        lines.append("Cancelling ones you no longer use is an easy saving.")
        return "\n".join(lines)


def answer_question(db: Session, user: User, question: str, today: date | None = None) -> ChatResponse:
    return Assistant(db, user, today or date.today()).answer(question)
