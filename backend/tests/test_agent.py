"""Assistant chat as an LLM agent (AI_ASSISTANT_MODE=agent), driven by a fake provider."""

import json
from datetime import date

import pytest

import app.services.ai.agent as agent_module
from app.core.config import settings
from app.db.session import engine
from app.services.ai.providers.base import AIRequestError, ChatStep, ToolCall


def ask(client, headers, *messages):
    msgs = [{"role": r, "content": c} for r, c in messages]
    resp = client.post("/api/ai/chat", json={"messages": msgs}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


@pytest.fixture
def agent_mode(monkeypatch, fake_ai):
    from app.services.ai import client as ai_client

    monkeypatch.setattr(settings, "ai_assistant_mode", "agent")
    monkeypatch.setattr(ai_client, "get_agent_provider", lambda: fake_ai)
    monkeypatch.setattr(agent_module, "needs_agent", lambda messages: True)  # routing tested separately


def test_agent_does_not_switch_on_receipt_or_guide_ai(monkeypatch):
    """The agent has its own provider; AI_PROVIDER (receipts, guide) stays off."""
    from app.services.ai import client as ai_client

    monkeypatch.setattr(settings, "ai_assistant_mode", "agent")
    assert settings.ai_provider == "off" or ai_client.get_provider() is None
    assert settings.ai_agent_provider == "ollama"  # free by default


def tool_results(fake_ai, call_index):
    """Tool results the agent sent back before the given model call."""
    convo = fake_ai.calls[call_index]["convo"]
    return [r for entry in convo if entry.get("role") == "tool" for r in entry["results"]]


def test_agent_combines_several_tools_for_one_question(client, auth_headers, categories, create_tx, fake_ai, agent_mode):
    month = date.today().strftime("%Y-%m")
    food = categories["Food & Dining"]["id"]
    create_tx(auth_headers, food, amount="450.00", description="Swiggy", transaction_date=date.today().isoformat())
    fake_ai.steps = [
        ChatStep(tool_calls=[
            ToolCall("c1", "get_month_summary", {"month": month}),
            ToolCall("c2", "get_savings_goals", {}),
        ]),
        ChatStep(text="You spent INR 450.00 this month, all on Food & Dining. You have no savings goals yet."),
    ]

    data = ask(client, auth_headers, ("user", "How much did I spend this month and how are my goals?"))

    assert data["answered_by"] == "agent"
    assert data["reply"].startswith("You spent INR 450.00")
    assert [d["tool"] for d in data["data_used"]] == ["get_month_summary", "get_savings_goals"]
    # The model got real figures for this user, not invented ones.
    summary = json.loads(tool_results(fake_ai, 1)[0].content)
    assert summary["expense"] == "450.00"
    # System prompt carries today's date, currency and the user's categories.
    system = fake_ai.calls[0]["convo"][0]["content"]
    assert date.today().isoformat() in system and "INR" in system and "Food & Dining" in system
    assert {t.name for t in fake_ai.calls[0]["tools"]} >= {"search_transactions", "get_budgets", "search_user_guide"}


def test_agent_sees_earlier_messages(client, auth_headers, fake_ai, agent_mode):
    fake_ai.steps = [ChatStep(text="Yes, the same as last month.")]
    ask(client, auth_headers, ("user", "What did I spend on food?"), ("assistant", "INR 3,000.00."),
        ("user", "Is that normal?"))
    convo = fake_ai.calls[0]["convo"]
    assert [m["content"] for m in convo[1:]] == ["What did I spend on food?", "INR 3,000.00.", "Is that normal?"]


def test_agent_only_reads_the_logged_in_users_data(client, auth_headers, other_headers, categories, create_tx,
                                                   fake_ai, agent_mode):
    other_food = client.get("/api/categories", headers=other_headers).json()
    food_id = next(c["id"] for c in other_food if c["name"] == "Food & Dining")
    create_tx(other_headers, food_id, amount="9999.00", description="Other user's dinner",
              transaction_date=date.today().isoformat())
    today = date.today().isoformat()
    fake_ai.steps = [
        ChatStep(tool_calls=[ToolCall("c1", "search_transactions",
                                      {"start_date": today, "end_date": today, "user_id": "someone-else"})]),
        ChatStep(text="No transactions today."),
    ]
    ask(client, auth_headers, ("user", "What did I spend today?"))
    result = json.loads(tool_results(fake_ai, 1)[0].content)
    assert result["matching_count"] == 0  # the extra user_id argument is ignored; the token decides


def test_bad_tool_calls_are_reported_back_to_the_model(client, auth_headers, fake_ai, agent_mode):
    fake_ai.steps = [
        ChatStep(tool_calls=[ToolCall("c1", "delete_everything", {}), ToolCall("c2", "get_budgets", {"month": "May"})]),
        ChatStep(text="Sorry, I can only read your data."),
    ]
    data = ask(client, auth_headers, ("user", "Delete all my data"))
    errors = tool_results(fake_ai, 1)
    assert all(r.is_error for r in errors)
    assert "unknown tool" in errors[0].content and "YYYY-MM" in errors[1].content
    assert data["answered_by"] == "agent"


def test_guide_tool_returns_sources(client, auth_headers, fake_ai, agent_mode):
    fake_ai.steps = [
        ChatStep(tool_calls=[ToolCall("c1", "search_user_guide", {"question": "How do I copy last month's budgets?"})]),
        ChatStep(text="Open Budgets and choose Copy previous month."),
    ]
    data = ask(client, auth_headers, ("user", "how do i copy budgets from last month"))
    assert data["sources"], "guide sections should be listed as sources"
    assert data["data_used"][0]["tool"] == "search_user_guide"


def test_no_db_connection_is_held_while_waiting_for_the_model(client, auth_headers, fake_ai, agent_mode, monkeypatch):
    month = date.today().strftime("%Y-%m")
    fake_ai.steps = [ChatStep(tool_calls=[ToolCall("c1", "get_budgets", {"month": month})]), ChatStep(text="Done.")]
    held = []
    real_step = fake_ai.chat_step

    def spy(convo, tools):
        held.append(engine.pool.checkedout())
        return real_step(convo, tools)

    monkeypatch.setattr(fake_ai, "chat_step", spy)
    ask(client, auth_headers, ("user", "budgets?"))
    assert held == [0, 0]


def _fails(*args, **kwargs):
    raise AIRequestError("model down")


def test_falls_back_when_ollama_is_not_running(client, auth_headers, monkeypatch):
    """Real Ollama provider pointed at a closed port: the user still gets an answer."""
    from app.services.ai import client as ai_client
    from app.services.ai.providers.ollama import OllamaProvider

    monkeypatch.setattr(settings, "ai_assistant_mode", "agent")
    monkeypatch.setattr(ai_client, "get_agent_provider",
                        lambda: OllamaProvider("http://127.0.0.1:9", "qwen2.5:7b", "gemma3:4b", 2.0))
    data = ask(client, auth_headers, ("user", "How much did I spend this month?"))
    assert data["answered_by"] == "assistant"


def test_falls_back_to_built_in_assistant_when_the_model_fails(client, auth_headers, fake_ai, agent_mode, monkeypatch):
    monkeypatch.setattr(fake_ai, "chat_step", _fails)
    data = ask(client, auth_headers, ("user", "How much did I spend this month?"))
    assert data["answered_by"] == "assistant"
    assert data["reply"]


def test_falls_back_when_the_agent_loops_too_long(client, auth_headers, fake_ai, agent_mode, monkeypatch):
    monkeypatch.setattr(settings, "ai_agent_max_steps", 2)
    fake_ai.steps = [ChatStep(tool_calls=[ToolCall(f"c{i}", "get_savings_goals", {})]) for i in range(2)]
    data = ask(client, auth_headers, ("user", "goals?"))
    assert data["answered_by"] == "assistant"
    assert len(fake_ai.calls) == 2


def test_falls_back_when_too_many_agent_requests_run(client, auth_headers, fake_ai, agent_mode, monkeypatch):
    import threading

    monkeypatch.setattr(agent_module, "_slots", threading.BoundedSemaphore(1))
    agent_module._slots.acquire()  # another request is using the only slot
    try:
        data = ask(client, auth_headers, ("user", "How much did I spend this month?"))
    finally:
        agent_module._slots.release()
    assert data["answered_by"] == "assistant"
    assert fake_ai.calls == []


def test_rules_mode_never_calls_the_model(client, auth_headers, fake_ai):
    assert settings.ai_assistant_mode == "rules"
    data = ask(client, auth_headers, ("user", "How much did I spend this month?"))
    assert data["answered_by"] == "assistant"
    assert fake_ai.calls == []


# --- routing and the figure guard ---------------------------------------------------------

from app.schemas.ai import ChatMessage  # noqa: E402


@pytest.mark.parametrize("question, expected", [
    ("How much did I spend this month?", False),          # built-in assistant is sure: instant
    ("Which subscriptions do I have?", False),
    ("How do I copy my budgets to next month?", False),   # user guide answers it
    ("Compare my food spending over the last 3 months with my food budget.", True),  # two topics
    ("Can I afford a 20000 trip and still stay on track with my savings goals?", True),
    ("how are my goals going", True),                      # unsure wording
])
def test_only_questions_the_built_in_assistant_cant_handle_go_to_the_agent(question, expected):
    assert agent_module.needs_agent([ChatMessage(role="user", content=question)]) is expected


def test_follow_ups_go_to_the_agent():
    msgs = [ChatMessage(role="user", content="How much did I spend this month?"),
            ChatMessage(role="assistant", content="INR 100.00"),
            ChatMessage(role="user", content="How much did I spend this month?")]
    assert agent_module.needs_agent(msgs) is True


def test_figure_guard_accepts_looked_up_amounts_and_rejects_invented_ones():
    tool = json.dumps({"expense": "186598.12", "food": "19405.49", "percent": "10.4"})
    assert agent_module.ungrounded_figures("You spent ₹1,86,598.12; food ₹19,405.49 (10.4%), about ₹19,405.", [tool]) == []
    assert agent_module.ungrounded_figures("Food: INR 15,000, budget INR 12,000", [tool]) == ["15,000", "12,000"]
    assert agent_module.ungrounded_figures("Total 186,598.12 + 20,000 = 206,598.12", [tool, "a 20000 trip"]) == ["206,598.12"]
    assert agent_module.ungrounded_figures("1. Open Budgets in 2026. 2. Copy 3 items.", []) == []


def test_invented_figures_are_never_shown(client, auth_headers, fake_ai, agent_mode):
    fake_ai.steps = [ChatStep(text="You spent INR 15,000.00 on food against a budget of INR 12,000.00.")]
    data = ask(client, auth_headers, ("user", "How much did I spend this month?"))
    assert data["answered_by"] == "assistant"
    assert "15,000.00" not in data["reply"]
