"""RAG over the user guide: content endpoint, retrieval, grounded answers and assistant routing."""

import pytest

from app.services.ai.providers.base import AIRequestError
from app.services.user_guide import is_how_to, load_guide, search_guide


def _ask_guide(client, headers, question: str) -> dict:
    resp = client.post("/api/guide/ask", json={"question": question}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _chat(client, headers, question: str) -> dict:
    resp = client.post("/api/ai/chat", json={"messages": [{"role": "user", "content": question}]}, headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


# --- content -------------------------------------------------------------------------


def test_guide_content_is_served_to_logged_in_users(client, auth_headers):
    assert client.get("/api/guide").status_code == 401
    body = client.get("/api/guide", headers=auth_headers).json()
    ids = [s["id"] for s in body["sections"]]
    assert {"transactions", "budgets", "goals", "reports", "assistant", "settings"} <= set(ids)
    assert body["faqs"] and body["start"]["link"]["to"] == "/transactions"


def test_guide_content_is_consistent():
    guide = load_guide()
    ids = [s["id"] for s in guide["sections"]]
    assert len(ids) == len(set(ids)), "section ids must be unique"
    assert all(f["section"] in ids for f in guide["faqs"]), "every FAQ must point at a real section"


# --- retrieval -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "question,section,expected_words",
    [
        ("How do I copy budgets to next month?", "budgets", "Copy last month"),
        ("how can I download a csv of my transactions", "reports", "Export CSV"),
        ("why can't I delete a category", "settings", "no transactions use them"),
        ("how do i change my password", "settings", "Change password"),
        ("what does near limit mean", "budgets", "80%"),
        ("how do i add money to a savings goal", "goals", "Add money"),
        ("does changing currency convert my amounts", "settings", "displayed"),
    ],
)
def test_questions_find_the_right_guide_section(client, auth_headers, question, section, expected_words):
    body = _ask_guide(client, auth_headers, question)
    assert body["found"] is True
    assert body["sources"][0]["section_id"] == section
    assert body["sources"][0]["link"] == f"/guide#{section}"
    assert expected_words in body["answer"]


def test_unrelated_question_is_not_found(client, auth_headers):
    body = _ask_guide(client, auth_headers, "what's the weather in Paris tomorrow")
    assert body["found"] is False and body["sources"] == []
    assert "couldn't find that in the user guide" in body["answer"]


def test_with_ai_off_the_answer_quotes_the_guide(client, auth_headers):
    body = _ask_guide(client, auth_headers, "How do I copy budgets to next month?")
    assert body["generated_by"] == "guide"
    assert body["answer"].startswith("From the user guide:")
    assert "1. Open Budgets" in body["answer"]  # steps are numbered, **bold** markers removed
    assert "**" not in body["answer"]


def test_ask_validates_input(client, auth_headers):
    assert client.post("/api/guide/ask", json={"question": ""}, headers=auth_headers).status_code == 422
    assert client.post("/api/guide/ask", json={"question": "x" * 501}, headers=auth_headers).status_code == 422
    assert client.post("/api/guide/ask", json={"question": "copy budgets"}).status_code == 401


# --- generation with an AI provider (faked) ------------------------------------------


def test_ai_writes_the_answer_only_from_guide_passages(client, auth_headers, fake_ai):
    fake_ai.reply({"found": True, "answer": "Open Budgets, pick the new month and select Copy last month."})
    body = _ask_guide(client, auth_headers, "How do I copy budgets to next month?")
    assert body == {
        "found": True,
        "answer": "Open Budgets, pick the new month and select Copy last month.",
        "sources": [{"title": "Set monthly budgets", "section_id": "budgets", "link": "/guide#budgets"}],
        "generated_by": "ollama",
    }
    call = fake_ai.calls[0]
    assert "ONLY" in call["system"]  # grounded: passages only
    assert "Copy last month" in call["prompt"] and "Question: How do I copy budgets" in call["prompt"]


def test_ai_failure_falls_back_to_the_guide_text(client, auth_headers, fake_ai):
    fake_ai.reply(AIRequestError("model crashed"))
    body = _ask_guide(client, auth_headers, "how do i change my password")
    assert body["found"] is True and body["generated_by"] == "guide"
    assert "Change password" in body["answer"]


def test_ai_saying_not_covered_falls_back_to_the_guide_text(client, auth_headers, fake_ai):
    fake_ai.reply({"found": False, "answer": ""})
    body = _ask_guide(client, auth_headers, "how do i change my password")
    assert body["generated_by"] == "guide" and "Change password" in body["answer"]


def test_no_ai_call_when_the_guide_has_nothing(client, auth_headers, fake_ai):
    body = _ask_guide(client, auth_headers, "what's the weather in Paris tomorrow")
    assert body["found"] is False and fake_ai.calls == []


# --- routing in the assistant --------------------------------------------------------


@pytest.mark.parametrize(
    "question",
    [
        "How do I copy budgets to next month?",
        "how do I delete a transaction",
        "how can I export my transactions",
        "why can't I delete a category",
        "what does near limit mean",
    ],
)
def test_how_to_questions_are_detected(question):
    assert is_how_to(question)


@pytest.mark.parametrize(
    "question",
    [
        "Where can I cut down costs next month?",
        "how can I save more next month?",
        "can I afford a new phone?",
        "how much did I spend on food last month?",
        "am I on track with my budgets",
        "how do i reduce my expenses",
        "why is my food budget over",
        "where does my money go?",
        "delete my last expense",
    ],
)
def test_money_questions_are_not_sent_to_the_guide(question):
    assert not is_how_to(question)


def test_assistant_answers_how_to_questions_from_the_guide(client, auth_headers):
    body = _chat(client, auth_headers, "How do I copy budgets to next month?")
    assert body["reply"].startswith("From the user guide:") and "Copy last month" in body["reply"]
    assert body["sources"][0]["link"] == "/guide#budgets"
    assert body["data_used"] == []


def test_assistant_still_answers_money_questions_from_data(client, auth_headers):
    body = _chat(client, auth_headers, "how much did I spend this month?")
    assert "From the user guide" not in body["reply"]
    assert body["sources"] == []


def test_assistant_explains_how_to_make_changes_it_cannot_make(client, auth_headers):
    body = _chat(client, auth_headers, "add a transaction for 500")
    assert "for you to confirm" in body["reply"] and "Add transaction" in body["reply"]
    assert body["data_used"] == [] and body["sources"][0]["section_id"] == "transactions"


def test_assistant_unknown_question_still_shows_help(client, auth_headers):
    body = _chat(client, auth_headers, "qwerty zxcv")
    assert "I can answer questions" in body["reply"] and body["sources"] == []


def test_search_needs_a_real_match():
    assert search_guide("qwerty zxcv") == []
    assert search_guide("hello") == []
