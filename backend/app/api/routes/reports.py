import threading

from fastapi import APIRouter
from fastapi.responses import Response
from pydantic import BaseModel

from app.core.dependencies import CurrentUser, DbSession, MonthParam
from app.schemas.report import MonthlyReport
from app.services.monthly_review import build_review, send_review
from app.services.report_service import build_monthly_report, export_month_csv
from app.utils.dates import format_month

router = APIRouter(prefix="/reports", tags=["reports"])


class MonthlyReviewPreview(BaseModel):
    subject: str
    body: str
    empty: bool


@router.get("/monthly-review", response_model=MonthlyReviewPreview)
def preview_monthly_review(month: MonthParam, current_user: CurrentUser, db: DbSession) -> MonthlyReviewPreview:
    """The monthly review email for a month, as text (figures only; the AI opening is added when sent)."""
    review = build_review(db, current_user, month, ai_summary=False)
    return MonthlyReviewPreview(subject=review.subject, body=review.body, empty=review.empty)


@router.post("/monthly-review/send", status_code=202)
def send_monthly_review_now(month: MonthParam, current_user: CurrentUser) -> dict:
    """Email me the review for a month now (e.g. to try it). Sent from a separate thread: writing the
    AI opening can take minutes on a laptop, and it shouldn't hold one of the API's request slots."""
    threading.Thread(target=send_review, args=(current_user.id, month, True), daemon=True).start()
    return {"detail": f"Your review for {format_month(month)} is on its way to {current_user.email}."}


@router.get("/monthly", response_model=MonthlyReport)
def monthly_report(month: MonthParam, current_user: CurrentUser, db: DbSession) -> MonthlyReport:
    return build_monthly_report(db, current_user, month)


@router.get("/monthly/export", response_class=Response)
def export_monthly_csv(month: MonthParam, current_user: CurrentUser, db: DbSession) -> Response:
    # UTF-8 BOM so Excel on Windows shows symbols such as ₹ correctly.
    content = "﻿" + export_month_csv(db, current_user.id, month)
    filename = f"spendwise-{format_month(month)}.csv"
    return Response(
        content=content,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
