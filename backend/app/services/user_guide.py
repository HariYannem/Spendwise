"""The SpendWise user guide as a searchable knowledge base (the "R" in RAG).

The guide lives in ``app/content/user_guide.json``. It's the single source of
truth: the User guide page renders it (GET /api/guide) and the assistant
searches it to answer "how do I...?" questions.

Retrieval is BM25 over small passages (each paragraph, each step-by-step list
and each FAQ). The guide is only a few dozen passages, so keyword ranking with
light stemming and synonyms is fast, free, works with AI switched off and
needs no vector database.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

GUIDE_PATH = Path(__file__).resolve().parent.parent / "content" / "user_guide.json"

# BM25 parameters and how good a match must be to count as an answer.
K1 = 1.5
B = 0.75
MIN_SCORE = 2.0  # below this the guide doesn't really cover the question
MIN_SCORE_UNSURE = 3.0  # stricter bar when the question isn't clearly a how-to

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_QUOTED_RE = re.compile(r"[\u201c\"][^\u201d\"]*[\u201d\"]")  # example sentences in quotes

STOPWORDS = frozenset(
    """a an and are as at be been but by can could do does did for from get got has have having how i if in into
    is it its me my of on or our please should so than that the their them then there these they this to too us
    was we what when where which who why will with would you your yours am also any just like want need tell show
    spendwise app guide way ways""".split()
)

# Words people use for the same thing. Each group maps to its first word.
_SYNONYM_GROUPS = [
    "export download csv excel spreadsheet",
    "delete remove erase bin",
    "edit change modify update rename fix",
    "budget limit",
    "receipt bill invoice photo scan",
    "copy reuse duplicate carry",
    "password login signin",
    "currency rupee rupees dollar inr usd",
    "transaction expense payment entry purchase",
    "add record create log enter set setup",
    "find search filter look",
    "dashboard overview home",
    "assistant chat chatbot ai bot",
    "forecast predict prediction projection estimate",
    "goal target",
    "privacy private",
]


def _stem(word: str) -> str:
    w = word
    if len(w) > 4 and w.endswith("ies"):
        w = w[:-3] + "y"
    elif len(w) > 5 and w.endswith("ing"):
        w = w[:-3]
        if len(w) > 2 and w[-1] == w[-2]:
            w = w[:-1]
    elif len(w) > 4 and w.endswith("ed"):
        w = w[:-2]
    elif len(w) > 4 and w.endswith(("ses", "xes", "ches", "shes")):
        w = w[:-2]
    elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
        w = w[:-1]
    if len(w) > 4 and w.endswith("e"):
        w = w[:-1]
    return w


def _build_synonyms() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for group in _SYNONYM_GROUPS:
        words = group.split()
        canonical = _stem(words[0])
        for w in words:
            mapping[_stem(w)] = canonical
    return mapping


SYNONYMS = _build_synonyms()


def tokens(text: str) -> list[str]:
    """Lower-case words without stopwords, stemmed and mapped to a shared synonym."""
    out = []
    for raw in _TOKEN_RE.findall(text.lower()):
        if raw in STOPWORDS or len(raw) < 2:
            continue
        stem = _stem(raw)
        out.append(SYNONYMS.get(stem, stem))
    return out


def plain(text: str) -> str:
    """Remove the **bold** markers used in the guide content."""
    return _BOLD_RE.sub(r"\1", text)


# --- the guide content ---------------------------------------------------------------


@lru_cache
def load_guide() -> dict:
    with GUIDE_PATH.open(encoding="utf-8") as f:
        return json.load(f)


@dataclass(frozen=True)
class Passage:
    """One searchable piece of the guide."""

    id: str
    kind: str  # "paragraph" | "steps" | "faq"
    section_id: str
    section_title: str
    title: str  # the step list's title, the FAQ question, or the section title
    text: str  # plain text of the passage
    items: tuple[str, ...] = ()  # numbered steps, for kind == "steps"

    @property
    def link(self) -> str:
        return f"/guide#{self.section_id}"


def _passages(guide: dict) -> list[Passage]:
    sections = {s["id"]: s for s in guide["sections"]}
    out: list[Passage] = []
    for s in guide["sections"]:
        for i, para in enumerate(s.get("paragraphs", [])):
            out.append(Passage(f"{s['id']}-p{i}", "paragraph", s["id"], s["title"], s["title"], plain(para)))
        for i, step in enumerate(s.get("steps", [])):
            items = tuple(plain(x) for x in step["items"])
            out.append(Passage(f"{s['id']}-s{i}", "steps", s["id"], s["title"], step["title"], " ".join(items), items))
    for faq in guide.get("faqs", []):
        sec = sections[faq["section"]]
        out.append(Passage(f"faq-{faq['id']}", "faq", sec["id"], sec["title"], faq["question"], plain(faq["answer"])))
    return out


class GuideIndex:
    """A small BM25 index over the guide's passages."""

    def __init__(self, passages: list[Passage]) -> None:
        self.passages = passages
        # Titles count twice: they say what a passage is about.
        # Quoted examples ("How much did I spend...") are left out so they don't attract money questions.
        self.docs = [
            Counter(tokens(_QUOTED_RE.sub(" ", f"{p.title} {p.title} {p.section_title} {p.text}"))) for p in passages
        ]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg_len = sum(self.lengths) / max(len(self.lengths), 1)
        df: Counter[str] = Counter()
        for d in self.docs:
            df.update(d.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def score(self, query_tokens: list[str], i: int) -> float:
        doc, length = self.docs[i], self.lengths[i]
        total = 0.0
        for t in set(query_tokens):
            tf = doc.get(t, 0)
            if not tf:
                continue
            total += self.idf[t] * tf * (K1 + 1) / (tf + K1 * (1 - B + B * length / self.avg_len))
        return total

    def search(self, query: str, limit: int = 3) -> list[tuple[Passage, float]]:
        q = tokens(query)
        if not q:
            return []
        ranked = sorted(((self.passages[i], self.score(q, i)) for i in range(len(self.passages))), key=lambda x: -x[1])
        return [(p, s) for p, s in ranked[:limit] if s > 0]


@lru_cache
def guide_index() -> GuideIndex:
    return GuideIndex(_passages(load_guide()))


STEPS_BOOST = 1.25  # "how do I...?" is best answered by a step-by-step list


def search_guide(question: str, limit: int = 3, strict: bool = False) -> list[tuple[Passage, float]]:
    """Best-matching passages, or [] when the guide doesn't cover the question."""
    hits = guide_index().search(question, limit=8)
    if re.match(r"\s*how\b", question, re.I):
        hits = sorted(((p, s * STEPS_BOOST if p.kind == "steps" else s) for p, s in hits), key=lambda x: -x[1])
    hits = hits[:limit]
    if not hits or hits[0][1] < (MIN_SCORE_UNSURE if strict else MIN_SCORE):
        return []
    return hits


# --- is it a "how do I use the app" question? ----------------------------------------

_HOW_TO_START = re.compile(
    r"^\s*(how\s+(do|can|should|would|to)\b|how\s+do\s+you\b|where\s+(do|can|is|are)\b|can\s+i\b|is\s+(it|there)\s+(possible|a\s+way)\b"
    r"|why\s+(can'?t|cannot|can\s+not|won'?t|doesn'?t|isn'?t)\b|what\s+(does|do|is|are)\b.*\b(mean|means)\b|what\s+happens\b"
    r"|explain\b|show\s+me\s+how\b|help\s+(me\s+)?(with|to)\b|steps?\s+to\b)",
    re.I,
)

# Verbs for doing something in the app, and words for its features and screens.
_ACTIONS = frozenset(
    tokens(
        """add create set setup edit delete copy export import upload scan record enter categorise categorize find
        search filter sort switch undo withdraw deposit contribute register reset move rename"""
    )
)
_FEATURES = frozenset(
    tokens(
        """see view open use work works mean means status colour colours color colors data account settings profile
        password currency category transaction budget goal report dashboard assistant quick receipt"""
    )
)

# Money words: "how can I save more" or "can I afford a phone" are about the user's data.
_MONEY_WORDS = frozenset(
    tokens("save saving savings cut reduce afford spend spent spending cost costs earn income left overspend cheaper less")
)


def is_how_to(question: str) -> bool:
    """True for questions about using SpendWise ("How do I copy budgets?"), not about the user's money."""
    if not _HOW_TO_START.search(question):
        return False
    words = set(tokens(question))
    if not words & (_ACTIONS | _FEATURES):
        return False
    # "how do I reduce my expenses" is about money; "how do I set a budget to save more" is about the app.
    return not (words & _MONEY_WORDS) or bool(words & _ACTIONS)
