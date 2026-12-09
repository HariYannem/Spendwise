"""Send email. EMAIL_MODE=log (default) writes the email to the server log; EMAIL_MODE=smtp sends it.

Free SMTP options: Gmail with an App Password (about 500 emails a day), or Brevo / Mailjet free tiers.
Callers must not hold a database connection while calling send_email: SMTP can take seconds.
"""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage

from app.core.config import settings

logger = logging.getLogger("spendwise.email")


class EmailError(Exception):
    pass


def send_email(to: str, subject: str, body: str) -> None:
    if settings.email_mode == "log":
        logger.warning("EMAIL (EMAIL_MODE=log, not sent)\nTo: %s\nSubject: %s\n\n%s", to, subject, body)
        return
    if not settings.smtp_host:
        raise EmailError("EMAIL_MODE=smtp but SMTP_HOST is not set")
    msg = EmailMessage()
    msg["From"] = settings.smtp_from or settings.smtp_username
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    try:
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as smtp:
            if settings.smtp_starttls:
                smtp.starttls()
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(msg)
    except (smtplib.SMTPException, OSError) as exc:
        raise EmailError(f"Couldn't send email: {exc}") from exc
