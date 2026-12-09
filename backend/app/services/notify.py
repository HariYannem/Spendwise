"""Send a notification email at most once, safely, from a background task.

    notify_once(user_id, "price_increase", str(tx.id), setting="email_alerts", compose=...)

1. Records (user, kind, key) first. The unique constraint means a second worker or a repeat check
   finds it and stops, so nobody gets the same email twice.
2. Builds the email while the session is open, then closes the session: no database connection is
   held while talking to the mail server.
3. Sends. If sending fails, the record is removed so the next check tries again.

Respects the user's switch (``setting``) and skips inactive users.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.notification import NotificationSent
from app.models.user import User
from app.services.email import EmailError, send_email

logger = logging.getLogger(__name__)

# compose(db, user) -> (subject, body), or None to send nothing after all
Composer = Callable[[Session, User], "tuple[str, str] | None"]


def notify_once(user_id: uuid.UUID, kind: str, key: str, setting: str, compose: Composer) -> bool:
    """Returns True if an email was sent."""
    with SessionLocal() as db:
        user = db.get(User, user_id)
        if user is None or not user.is_active or not getattr(user, setting, True):
            return False
        record = NotificationSent(user_id=user_id, kind=kind, key=key[:200])
        db.add(record)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return False  # already sent
        message = compose(db, user)
        to = user.email
        if message is None:
            db.delete(record)
            db.commit()
            return False
    subject, body = message
    try:
        send_email(to, subject, body)
    except EmailError as exc:
        logger.warning("%s email not sent: %s", kind, exc)
        with SessionLocal() as db:
            db.execute(delete(NotificationSent).where(NotificationSent.id == record.id))
            db.commit()
        return False
    return True


def already_sent(user_id: uuid.UUID, kind: str, key: str) -> bool:
    """Cheap check before doing expensive work (like asking the model for a tip) for an alert."""
    with SessionLocal() as db:
        return db.scalar(select(NotificationSent.id).where(
            NotificationSent.user_id == user_id, NotificationSent.kind == kind,
            NotificationSent.key == key[:200])) is not None


FOOTER_ALERTS = "To stop these emails, turn off budget & spending alerts in SpendWise Settings."
FOOTER_REMINDERS = "To stop these emails, turn off bill reminders in SpendWise Settings."
