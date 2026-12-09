"""A tiny scheduler that runs inside the API process: every SCHEDULER_INTERVAL_SECONDS it runs the
due jobs in a worker thread: the monthly review email and bill reminders.

It's safe with several API workers: each job records what it sent (unique per user and month),
so a second worker finds nothing left to do. Turn it off with SCHEDULER_ENABLED=false (tests do).
"""

from __future__ import annotations

import asyncio
import logging

from starlette.concurrency import run_in_threadpool

from app.core.config import settings

logger = logging.getLogger(__name__)


def run_due_jobs() -> None:
    from app.services.monthly_review import send_due_reviews
    from app.services.recurring import send_bill_reminders

    send_due_reviews()
    send_bill_reminders()  # each bill is reminded once per due date, so running hourly is fine


async def scheduler_loop() -> None:
    await asyncio.sleep(30)  # let the API finish starting
    while True:
        try:
            await run_in_threadpool(run_due_jobs)
        except Exception:
            logger.exception("Scheduled job failed")
        await asyncio.sleep(settings.scheduler_interval_seconds)
