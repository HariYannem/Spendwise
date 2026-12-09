from fastapi import APIRouter, HTTPException, UploadFile, status
from pydantic import BaseModel

from app.core.dependencies import CurrentUser, DbSession
from app.schemas.ai import ProposedAction
from app.services.statement_import import MAX_BYTES, StatementError, import_statement

router = APIRouter(prefix="/imports", tags=["imports"])


class DuplicateRow(BaseModel):
    date: str
    description: str
    amount: str
    transaction_type: str


class StatementImportResponse(BaseModel):
    file_name: str
    rows_read: int
    # Transactions ready to confirm (nothing is saved yet).
    actions: list[ProposedAction]
    # Rows that match a transaction already in SpendWise; not proposed again.
    duplicates: list[DuplicateRow]
    unreadable: int


@router.post("/statement", response_model=StatementImportResponse)
def statement(file: UploadFile, current_user: CurrentUser, db: DbSession) -> StatementImportResponse:
    """Read a bank statement (CSV, or a text PDF) and return one card per new transaction to confirm."""
    data = file.file.read(MAX_BYTES + 1)
    name = file.filename or "statement"
    try:
        result = import_statement(db, current_user, data, name)
    except StatementError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return StatementImportResponse(
        file_name=name, rows_read=result.rows_read, actions=result.actions,
        duplicates=[DuplicateRow(**d) for d in result.duplicates], unreadable=result.unreadable,
    )
