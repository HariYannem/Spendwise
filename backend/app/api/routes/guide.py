"""The user guide: its content, and answers to questions about it (RAG)."""

from fastapi import APIRouter

from app.core.dependencies import CurrentUser
from app.schemas.guide import GuideAnswer, GuideAskRequest, GuideContent
from app.services.ai.guide_answer import answer_from_guide
from app.services.user_guide import load_guide

router = APIRouter(prefix="/guide", tags=["guide"])


@router.get("", response_model=GuideContent)
def get_guide(current_user: CurrentUser) -> GuideContent:
    return GuideContent.model_validate(load_guide())


@router.post("/ask", response_model=GuideAnswer)
def ask_guide(payload: GuideAskRequest, current_user: CurrentUser) -> GuideAnswer:
    return answer_from_guide(payload.question)
