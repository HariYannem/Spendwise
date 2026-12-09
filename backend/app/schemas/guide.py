from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints


class GuideLink(BaseModel):
    to: str
    label: str


class GuideStepList(BaseModel):
    title: str
    items: list[str]


class GuideSection(BaseModel):
    id: str
    title: str
    link: GuideLink | None = None
    paragraphs: list[str] = Field(default_factory=list)
    steps: list[GuideStepList] = Field(default_factory=list)


class GuideFaq(BaseModel):
    id: str
    section: str
    question: str
    answer: str


class GuideStart(BaseModel):
    title: str
    text: str
    link: GuideLink | None = None


class GuideContent(BaseModel):
    """The whole user guide. Text may contain **bold** markers."""

    title: str
    subtitle: str
    start: GuideStart | None = None
    sections: list[GuideSection]
    faqs: list[GuideFaq] = Field(default_factory=list)
    closing_tip: str | None = None


class GuideSource(BaseModel):
    """A part of the user guide an answer came from."""

    title: str
    section_id: str
    link: str  # e.g. "/guide#budgets"


class GuideAskRequest(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class GuideAnswer(BaseModel):
    found: bool
    answer: str
    sources: list[GuideSource]
    # "guide": passages from the guide, quoted as written; otherwise the AI provider that wrote the answer from them.
    generated_by: Literal["guide", "ollama", "anthropic"]
