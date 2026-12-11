import uuid

from fastapi import APIRouter, HTTPException, status
from sqlalchemy.exc import IntegrityError

from app.api.utils import not_found, reject_nulls
from app.core.dependencies import CurrentUser, DbSession
from app.models.tag import Tag
from app.schemas.tag import (
    TagCandidates,
    TagCreate,
    TagRead,
    TagSummary,
    TagTransactionsChange,
    TagTransactionsResult,
    TagUpdate,
)
from app.services.tag_service import (
    build_summary,
    change_tag_transactions,
    find_tag_by_name,
    get_owned_tag,
    list_tags,
    tag_stats,
    to_read,
    trip_candidates,
)

router = APIRouter(prefix="/tags", tags=["tags"])

DUPLICATE = "You already have a tag with this name"


def _owned(db, user_id: uuid.UUID, tag_id: uuid.UUID) -> Tag:
    tag = get_owned_tag(db, user_id, tag_id)
    if tag is None:
        raise not_found("Tag")
    return tag


def _read(db, user_id: uuid.UUID, tag: Tag) -> TagRead:
    return to_read(tag, tag_stats(db, user_id, [tag.id]).get(tag.id))


def _commit_or_conflict(db) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE)


@router.get("", response_model=list[TagRead])
def get_tags(current_user: CurrentUser, db: DbSession) -> list[TagRead]:
    """The user's tags with usage totals: trips first (newest first), then plain tags by name."""
    return list_tags(db, current_user.id)


@router.post("", response_model=TagRead, status_code=status.HTTP_201_CREATED)
def create_tag(payload: TagCreate, current_user: CurrentUser, db: DbSession) -> TagRead:
    if find_tag_by_name(db, current_user.id, payload.name):
        raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE)
    tag = Tag(user_id=current_user.id, **payload.model_dump())
    db.add(tag)
    _commit_or_conflict(db)
    db.refresh(tag)
    return _read(db, current_user.id, tag)


@router.get("/{tag_id}", response_model=TagRead)
def get_tag(tag_id: uuid.UUID, current_user: CurrentUser, db: DbSession) -> TagRead:
    return _read(db, current_user.id, _owned(db, current_user.id, tag_id))


@router.patch("/{tag_id}", response_model=TagRead)
def update_tag(tag_id: uuid.UUID, payload: TagUpdate, current_user: CurrentUser, db: DbSession) -> TagRead:
    tag = _owned(db, current_user.id, tag_id)
    data = payload.model_dump(exclude_unset=True)
    reject_nulls(data, ["name", "color"])
    if "name" in data and find_tag_by_name(db, current_user.id, data["name"], exclude_id=tag.id):
        raise HTTPException(status.HTTP_409_CONFLICT, DUPLICATE)

    start = data.get("start_date", tag.start_date)
    end = data.get("end_date", tag.end_date)
    budget = data.get("budget", tag.budget)
    if (start is None) != (end is None):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A trip needs both a start date and an end date")
    if start and end and start > end:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "The trip's end date must be on or after its start date")
    if start and end and (end - start).days > 366:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A trip can last at most a year")
    if budget is not None and start is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "A budget can only be set on a trip (a tag with dates)")

    for key, value in data.items():
        setattr(tag, key, value)
    _commit_or_conflict(db)
    db.refresh(tag)
    return _read(db, current_user.id, tag)


@router.delete("/{tag_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_tag(tag_id: uuid.UUID, current_user: CurrentUser, db: DbSession) -> None:
    """Removes the tag from its transactions; the transactions themselves are kept."""
    db.delete(_owned(db, current_user.id, tag_id))
    db.commit()


@router.get("/{tag_id}/summary", response_model=TagSummary)
def get_tag_summary(tag_id: uuid.UUID, current_user: CurrentUser, db: DbSession) -> TagSummary:
    return build_summary(db, current_user.id, _owned(db, current_user.id, tag_id))


@router.get("/{tag_id}/candidates", response_model=TagCandidates)
def get_trip_candidates(tag_id: uuid.UUID, current_user: CurrentUser, db: DbSession) -> TagCandidates:
    """Expenses in the trip's dates that aren't tagged yet. Regular bills (rent, utilities...) start unticked."""
    tag = _owned(db, current_user.id, tag_id)
    try:
        return trip_candidates(db, current_user.id, tag)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))


@router.post("/{tag_id}/transactions", response_model=TagTransactionsResult)
def change_transactions(
    tag_id: uuid.UUID, payload: TagTransactionsChange, current_user: CurrentUser, db: DbSession
) -> TagTransactionsResult:
    """Tag (add) and untag (remove) several transactions at once."""
    tag = _owned(db, current_user.id, tag_id)
    added, removed = change_tag_transactions(db, current_user.id, tag, payload.add, payload.remove)
    stats = tag_stats(db, current_user.id, [tag.id]).get(tag.id)
    return TagTransactionsResult(added=added, removed=removed, transaction_count=stats.count if stats else 0)
