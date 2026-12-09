"""RAG over the user guide: retrieve guide passages, then answer only from them.

1. Retrieve: BM25 search over the guide (app/services/user_guide.py).
2. Augment: the best passages go into the prompt, numbered.
3. Generate: with AI_PROVIDER=ollama or anthropic the model writes a short answer
   from those passages only. With AI_PROVIDER=off, or if the model fails or says
   the passages don't cover the question, the passages themselves are the answer.

Either way the answer links to the guide sections it came from.
"""

from __future__ import annotations

from app.schemas.guide import GuideAnswer, GuideSource
from app.services.ai import client as ai_client
from app.services.user_guide import Passage, search_guide

NOT_FOUND = (
    "I couldn't find that in the user guide. Try asking another way, for example "
    "“How do I copy budgets to next month?”, or open the User guide page."
)

SYSTEM_PROMPT = (
    "You are the help assistant for SpendWise, a personal finance app. Answer the user's question about how to use "
    "SpendWise using ONLY the numbered user-guide passages provided. Do not add steps, buttons, features or facts "
    "that are not in the passages. Keep the answer short and practical: a sentence or two, or numbered steps when "
    "the passages give steps. Use the exact button and page names from the passages. If the passages do not answer "
    "the question, set found to false and leave answer empty."
)

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "found": {"type": "boolean", "description": "true only if the passages answer the question"},
        "answer": {"type": "string", "description": "the answer, written only from the passages"},
    },
    "required": ["found", "answer"],
    "additionalProperties": False,
}

# A second passage is added to the quoted answer only if it is from the same section and nearly as relevant.
SECOND_PASSAGE_RATIO = 0.75


def _sources(passages: list[Passage]) -> list[GuideSource]:
    seen: dict[str, GuideSource] = {}
    for p in passages:
        if p.section_id not in seen:
            seen[p.section_id] = GuideSource(title=p.section_title, section_id=p.section_id, link=p.link)
    return list(seen.values())


def _passage_text(p: Passage) -> str:
    if p.kind == "steps":
        return f"{p.title}:\n" + "\n".join(f"{i}. {item}" for i, item in enumerate(p.items, 1))
    if p.kind == "faq":
        return p.text
    return p.text


def quoted_answer(hits: list[tuple[Passage, float]]) -> tuple[str, list[Passage]]:
    """The answer built from the guide's own words (no AI needed)."""
    top, top_score = hits[0]
    used = [top]
    for p, score in hits[1:]:
        if p.section_id == top.section_id and p.kind != top.kind and score >= top_score * SECOND_PASSAGE_RATIO:
            used.append(p)
            break
    text = "\n\n".join(_passage_text(p) for p in used)
    return f"From the user guide:\n{text}", used


def _prompt(question: str, passages: list[Passage]) -> str:
    blocks = []
    for i, p in enumerate(passages, 1):
        blocks.append(f"[{i}] {p.section_title} — {p.title}\n{_passage_text(p)}")
    return "User-guide passages:\n\n" + "\n\n".join(blocks) + f"\n\nQuestion: {question}"


def answer_from_guide(question: str, *, strict: bool = False, use_ai: bool = True) -> GuideAnswer:
    """Answer a how-to question from the user guide. ``found`` is False when the guide doesn't cover it."""
    hits = search_guide(question, limit=3, strict=strict)
    if not hits:
        return GuideAnswer(found=False, answer=NOT_FOUND, sources=[], generated_by="guide")

    quoted, used = quoted_answer(hits)
    provider = ai_client.get_provider() if use_ai else None
    if provider is not None:
        passages = [p for p, _ in hits]
        try:
            result = ai_client.structured_call(
                system=SYSTEM_PROMPT, prompt=_prompt(question, passages), schema=ANSWER_SCHEMA, max_tokens=800
            )
            answer = str(result.get("answer") or "").strip()
            if result.get("found") is True and answer:
                return GuideAnswer(found=True, answer=answer, sources=_sources(passages), generated_by=provider.name)
        except (ai_client.AIUnavailableError, ai_client.AIRequestError):
            pass  # fall back to the guide's own words below

    return GuideAnswer(found=True, answer=quoted, sources=_sources(used), generated_by="guide")
