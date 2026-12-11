"""SpendWise assistant as an agent: an LLM decides which read-only tools to call, and in what order.

Why: the built-in assistant (app/services/ml/assistant.py) classifies a question into one intent
and answers it with fixed rules. That is fast and free, but it can't combine several lookups
("compare my food spending over 3 months with my budget and say if I can afford a 20k trip"),
follow up on earlier messages, or cope with wording it hasn't seen. The agent can.

How one request works:
1. Build a system prompt (today, currency, the user's categories) and the chat history.
2. Ask the model. It either answers, or asks for one or more tools (ChatTools in chat.py, plus
   search_user_guide).
3. Run each tool for the logged-in user only and send the results back. Repeat, at most
   AI_AGENT_MAX_STEPS times.
4. Return the answer with the list of data it used (shown under the answer in the app).

Safety and load rules (from the stress tests):
- Tools are read-only and always use the user from the login token; the model never picks a user.
- The DB session is closed before every model call, so a request waiting 2-20 s on the model
  holds no pooled connection. Tools open a fresh connection only while they run.
- At most AI_AGENT_MAX_CONCURRENT agent requests run per worker. Past that, or if the model is
  unavailable or fails, the caller falls back to the built-in assistant, so chat always answers.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models.category import Category
from app.models.user import User
from app.schemas.ai import ChatMessage, ChatResponse, ProposedAction, ToolCallSummary
from app.schemas.guide import GuideSource
from app.services.ai import client as ai_client
from app.services.ai.actions import PROPOSERS, READERS, looks_like_command
from app.services.ai.chat import MAX_TX_RESULTS, ChatTools, ToolInputError
from app.services.ai.guide_answer import answer_from_guide
from app.services.ml.entry_parser import find_payment_method
from app.services.ai.providers.base import AIRequestError, AIUnavailableError, ToolCall, ToolResult, ToolSpec
from app.services.category_service import accessible_categories_filter
from app.models.tag import Tag
from app.utils.dates import add_months

logger = logging.getLogger(__name__)

MAX_HISTORY = 20  # earlier messages sent to the model; older ones are dropped

SYSTEM_TEMPLATE = """You are the SpendWise assistant. You answer questions about one user's own personal finances, and how to use the SpendWise app, using the tools provided.

Today is {today}. This month is {this_month}, last month was {last_month}; months are always written YYYY-MM. The user's currency is {currency}. Their categories are: {categories}. Their tags and trips are: {tags}.

Rules:
- Always use the tools to look up figures. Never guess or invent numbers. If a tool returns an error, fix the input and call it again.
- Quote amounts exactly as the tools return them. Do not calculate new amounts (no sums, differences or rates of your own); compare in words instead, e.g. "well above your budget of 2000.00".
- Prefer the ready-made lookups: compare_category_with_budget for "spending vs budget" questions, check_affordability for "can I afford" questions. Use their "result", "summary" and "verdict" fields as your conclusion.
- You cannot save anything yourself. When the user asks to add a transaction, set a budget or put money into a savings goal, call propose_transaction, propose_budget or propose_goal_deposit once per change. Each shows the user a card with a Confirm button; nothing is saved until they press it. Then say briefly what you prepared and ask them to check and confirm. Never say it has been saved.
- You cannot edit or delete existing transactions or goals. If asked to, say so and name the page to use (Transactions, Budgets, Goals).
- For questions about one of the user's tags or trips (for example "How much did my Goa trip cost?"), use get_tag_summary; a trip's transactions are the ones with its tag, whatever their descriptions say.
- For "how do I..." questions about the app, use search_user_guide.
- Say which period and filters you used (for example "for October 2026, category Food & Dining").
- If the tools can't answer the question, say so plainly instead of guessing.
- Keep answers short and friendly. Use plain text; short lists are fine."""

_MONTH = {"type": "string", "description": "Month as YYYY-MM"}

TOOLS: list[ToolSpec] = [
    ToolSpec(
        "get_month_summary",
        "Income, spending, net and savings rate for one month, plus spending and income broken down by category.",
        {"type": "object", "properties": {"month": _MONTH}, "required": ["month"], "additionalProperties": False},
    ),
    ToolSpec(
        "search_transactions",
        "Find the user's transactions in a date range, optionally filtered by type, exact category name, or text in "
        f"the description/notes. Returns the count and totals of all matches and up to {MAX_TX_RESULTS} of them, largest first.",
        {
            "type": "object",
            "properties": {
                "start_date": {"type": "string", "description": "First day, YYYY-MM-DD"},
                "end_date": {"type": "string", "description": "Last day (inclusive), YYYY-MM-DD"},
                "transaction_type": {"type": "string", "enum": ["income", "expense"]},
                "category": {"type": "string", "description": "Exact category name from the user's list"},
                "text": {"type": "string", "description": "Text to look for in description or notes, e.g. a merchant"},
                "tag": {"type": "string", "description": "Only transactions with this tag, by name"},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_TX_RESULTS},
            },
            "required": ["start_date", "end_date"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        "get_tag_summary",
        "Everything about one tag or trip: total spent, number of expenses, trip dates and length, spending per day, "
        "budget used and remaining, spending by category and the biggest expenses. Use this for trip questions.",
        {
            "type": "object",
            "properties": {"tag": {"type": "string", "description": "Tag or trip name from the user's list"}},
            "required": ["tag"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        "get_budgets",
        "Budgets for one month: limit, amount spent, remaining, percent used and status.",
        {"type": "object", "properties": {"month": _MONTH}, "required": ["month"], "additionalProperties": False},
    ),
    ToolSpec(
        "get_savings_goals",
        "All savings goals: target, amount saved, progress, target date and the monthly amount still needed.",
        {"type": "object", "properties": {}, "additionalProperties": False},
    ),
    ToolSpec(
        "get_monthly_trend",
        "Income, spending and net per month for several months ending at end_month.",
        {
            "type": "object",
            "properties": {"end_month": _MONTH, "months": {"type": "integer", "minimum": 1, "maximum": 12}},
            "required": ["end_month"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        "compare_category_with_budget",
        "Spending in one expense category against its budget, month by month, already compared: each month says "
        "'over budget by X', 'under budget by X' or 'no budget set'. Use this for any spending-vs-budget question.",
        {
            "type": "object",
            "properties": {
                "category": {"type": "string", "description": "Expense category, e.g. Food & Dining (or just 'food')"},
                "months": {"type": "integer", "minimum": 1, "maximum": 12, "description": "How many months, default 3"},
                "end_month": {"type": "string", "description": "Last month as YYYY-MM, default this month"},
            },
            "required": ["category"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        "check_affordability",
        "Whether the user can afford a purchase this month: income, expected spending, what is left, what the "
        "savings goals need per month, and a ready verdict. Use this for any 'can I afford' question.",
        {
            "type": "object",
            "properties": {"amount": {"type": "number", "description": "Price of the purchase"}},
            "required": ["amount"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        "propose_transaction",
        "Prepare a new transaction for the user to confirm. Does NOT save it.",
        {
            "type": "object",
            "properties": {
                "amount": {"type": "number"},
                "description": {"type": "string", "description": "Merchant or what it was for, e.g. Swiggy"},
                "category": {"type": "string", "description": "Category name from the user's list"},
                "transaction_type": {"type": "string", "enum": ["expense", "income"]},
                "date": {"type": "string", "description": "YYYY-MM-DD, default today"},
                "payment_method": {"type": "string",
                                   "enum": ["cash", "upi", "debit_card", "credit_card", "net_banking", "bank_transfer", "wallet"]},
            },
            "required": ["amount", "description", "category"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        "propose_budget",
        "Prepare a monthly budget (new or changed) for one expense category, for the user to confirm. Does NOT save it.",
        {
            "type": "object",
            "properties": {
                "category": {"type": "string"},
                "amount": {"type": "number"},
                "month": {"type": "string", "description": "YYYY-MM, default this month"},
            },
            "required": ["category", "amount"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        "propose_goal_deposit",
        "Prepare a deposit into one savings goal, for the user to confirm. Does NOT save it.",
        {
            "type": "object",
            "properties": {"goal": {"type": "string", "description": "Goal name"}, "amount": {"type": "number"}},
            "required": ["goal", "amount"],
            "additionalProperties": False,
        },
    ),
    ToolSpec(
        "search_user_guide",
        "Look up how to do something in the SpendWise app (adding transactions, budgets, goals, reports, receipts...). "
        "Returns the matching user-guide passages.",
        {
            "type": "object",
            "properties": {"question": {"type": "string", "description": "The how-to question, in plain words"}},
            "required": ["question"],
            "additionalProperties": False,
        },
    ),
]

_slots = threading.BoundedSemaphore(max(1, settings.ai_agent_max_concurrent))


class AgentBusyError(Exception):
    """Too many agent requests are already running in this worker."""


def agent_enabled() -> bool:
    return settings.ai_assistant_mode == "agent"


def _system_prompt(db: Session, user: User, today: date) -> str:
    names = db.scalars(
        select(Category.name).where(accessible_categories_filter(user.id)).order_by(Category.name)
    ).all()
    return SYSTEM_TEMPLATE.format(
        today=today.isoformat(),
        this_month=f"{today:%Y-%m}",
        last_month=f"{add_months(today.replace(day=1), -1):%Y-%m}",
        currency=user.preferred_currency,
        categories=", ".join(dict.fromkeys(names)) or "none yet",
        tags=", ".join(
            db.scalars(select(Tag.name).where(Tag.user_id == user.id).order_by(Tag.name)).all()
        ) or "none yet",
    )


def run_agent(db: Session, user: User, messages: list[ChatMessage], today: date | None = None) -> ChatResponse:
    """Answer with the LLM agent. Raises AIUnavailableError / AIRequestError / AgentBusyError on failure."""
    if not _slots.acquire(blocking=False):
        raise AgentBusyError()
    try:
        return _run(db, user, messages, today or date.today())
    finally:
        _slots.release()


def _run(db: Session, user: User, messages: list[ChatMessage], today: date) -> ChatResponse:
    provider = ai_client.get_agent_provider()
    tools = ChatTools(db, user)
    system = _system_prompt(db, user, today)
    history = [{"role": m.role, "content": m.content} for m in messages[-MAX_HISTORY:]]
    convo = provider.chat_start(system, history)
    used: list[ToolCallSummary] = []
    sources: list[GuideSource] = []
    actions: list[ProposedAction] = []
    user_text = messages[-1].content
    ctx = _ToolContext(db, user, today, tools, used, sources, actions, user_text)
    evidence = [m.content for m in messages if m.role == "user"]  # where figures may come from

    for _ in range(settings.ai_agent_max_steps):
        db.close()  # never hold a pooled connection while waiting for the model
        step = provider.chat_step(convo, TOOLS)
        if not step.tool_calls:
            if step.truncated:
                raise AIRequestError("The answer was too long. Try a narrower question.")
            reply = step.text.strip()
            if not reply:
                raise AIRequestError("The AI returned an empty answer.")
            unsupported = ungrounded_figures(reply, evidence)
            if unsupported:
                # Small local models sometimes invent or miscalculate amounts. Never show those.
                raise AIRequestError(f"Answer had figures not found in the data: {', '.join(unsupported[:5])}")
            return ChatResponse(reply=reply, data_used=used, sources=sources, actions=actions, answered_by="agent")

        results = [_run_tool(ctx, call) for call in step.tool_calls]
        for r in results:
            if r.is_error:
                logger.info("Agent tool %s failed: %s", r.call.name, r.content[:200])
            else:
                evidence.append(r.content)
        provider.chat_add_tool_results(convo, results)

    raise AIRequestError("That question needed too many steps. Try asking something more specific.")


@dataclass
class _ToolContext:
    db: Session
    user: User
    today: date
    tools: ChatTools
    used: list[ToolCallSummary]
    sources: list[GuideSource]
    actions: list[ProposedAction]
    user_text: str = ""  # the user's latest message, to check details the model fills in


MAX_ACTIONS = 5  # proposals per answer


def _run_tool(ctx: _ToolContext, call: ToolCall) -> ToolResult:
    args = call.arguments if isinstance(call.arguments, dict) else None
    if args is None:
        return ToolResult(call, "Error: tool input must be an object", is_error=True)

    if call.name == "search_user_guide":
        question = args.get("question")
        if not isinstance(question, str) or not question.strip():
            return ToolResult(call, "Error: question is required", is_error=True)
        guide = answer_from_guide(question, use_ai=False)  # quoted passages; the agent writes the answer
        ctx.used.append(ToolCallSummary(tool=call.name, description=f'User guide: "{question.strip()[:80]}"'))
        ctx.sources.extend(s for s in guide.sources if s not in ctx.sources)
        return ToolResult(call, guide.answer if guide.found else "The user guide doesn't cover this.")

    if call.name in READERS:
        try:
            data, summary = READERS[call.name](ctx.db, ctx.user, args, ctx.today)
        except ToolInputError as exc:
            return ToolResult(call, f"Error: {exc}", is_error=True)
        ctx.used.append(ToolCallSummary(tool=call.name, description=summary))
        return ToolResult(call, json.dumps(data))

    if call.name in PROPOSERS:
        if len(ctx.actions) >= MAX_ACTIONS:
            return ToolResult(call, f"Error: at most {MAX_ACTIONS} changes per answer", is_error=True)
        if call.name == "propose_transaction":
            # Small models fill in details nobody gave (e.g. "UPI"). Use only what the user said.
            said, _ = find_payment_method(ctx.user_text)
            allowed = ("amount", "description", "category", "transaction_type", "date")
            args = {**{k: args[k] for k in allowed if k in args}, "payment_method": said.value if said else None}
        try:
            action = PROPOSERS[call.name](ctx.db, ctx.user, args, ctx.today)
        except ToolInputError as exc:
            return ToolResult(call, f"Error: {exc}", is_error=True)
        ctx.actions.append(action)
        return ToolResult(call, json.dumps({
            "prepared": action.title, "details": action.details,
            "status": "NOT saved yet - shown to the user with a Confirm button",
        }))

    content, summary, is_error = ctx.tools.run(call.name, args)
    if summary:
        ctx.used.append(ToolCallSummary(tool=call.name, description=summary))
    return ToolResult(call, content, is_error=is_error)


# --- guard: every amount in an answer must come from the data ---------------------------

_NUMBER_RE = re.compile(r"(?<![\w.])\d{1,3}(?:,\d{2,3})+(?:\.\d+)?(?![\w])|(?<![\w.,])\d+(?:\.\d+)?(?![\w])")


def _numbers(text: str) -> list[tuple[str, Decimal]]:
    out = []
    for raw in _NUMBER_RE.findall(text):
        try:
            out.append((raw, Decimal(raw.replace(",", ""))))
        except InvalidOperation:
            continue
    return out


def ungrounded_figures(reply: str, evidence: list[str]) -> list[str]:
    """Amounts in ``reply`` that appear in none of the tool results or the user's own messages.

    Small whole numbers (days, counts, list steps) and years are ignored. A figure may be the
    rounded or truncated form of a looked-up amount ("19,405" for 19405.49).
    """
    allowed: set[Decimal] = set()
    for text in evidence:
        for _, value in _numbers(text):
            allowed.update({value, value.to_integral_value(ROUND_DOWN), value.to_integral_value(ROUND_HALF_UP),
                            value.quantize(Decimal("0.1"), ROUND_HALF_UP)})
    bad = []
    for raw, value in _numbers(reply):
        whole = value == value.to_integral_value()
        if whole and (value < 100 or 1900 <= value <= 2100) and "," not in raw:
            continue
        if value not in allowed:
            bad.append(raw)
    return bad


# --- routing: which questions are worth the (slow) agent --------------------------------

_TOPICS = {
    "spending": r"spen[dt]|spending|expens|costs?\b|paid|pay\b",
    "budget": r"budget",
    "goals": r"goal|saving|save\b",
    "income": r"income|salary|earn",
    "afford": r"afford|\btrip\b|\bbuy\b|purchase",
    "subscriptions": r"subscription",
}
_TOPIC_RES = {k: re.compile(v, re.I) for k, v in _TOPICS.items()}
AGENT_CONFIDENCE = 0.6


def needs_agent(messages: list[ChatMessage]) -> bool:
    """True for questions the built-in assistant can't answer well: follow-ups, questions that
    mix several topics, and wording it doesn't recognise. Everything else stays instant."""
    from app.services.ml.assistant import classify_intent, is_how_to

    question = messages[-1].content
    if sum(1 for m in messages if m.role == "user") > 1:
        return True  # follow-up: the built-in assistant only sees the last message
    if is_how_to(question):
        return False  # the user guide answers these instantly
    if looks_like_command(question):
        return True  # a change request quick_action couldn't handle alone (e.g. several in one sentence)
    if sum(1 for r in _TOPIC_RES.values() if r.search(question)) >= 2:
        return True
    intent, confidence = classify_intent(question)
    return intent is None or confidence < AGENT_CONFIDENCE


def try_agent(db: Session, user: User, messages: list[ChatMessage], today: date | None = None) -> ChatResponse | None:
    """The agent's answer, or None when the caller should use the built-in assistant instead."""
    if not agent_enabled() or not needs_agent(messages):
        return None
    try:
        return run_agent(db, user, messages, today)
    except AgentBusyError:
        logger.info("Assistant agent busy; answering with the built-in assistant")
    except (AIUnavailableError, AIRequestError) as exc:
        logger.warning("Assistant agent failed (%s); answering with the built-in assistant", exc)
    return None
