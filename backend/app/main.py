import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from app.api.routes import (
    ai,
    auth,
    budgets,
    categories,
    dashboard,
    forecast,
    goals,
    guide,
    imports,
    reports,
    tags,
    transactions,
)
from app.core.concurrency import ConcurrencyLimitMiddleware, pool_timeout_handler
from app.core.config import settings
from app.core.dependencies import DbSession
from app.jobs.scheduler import scheduler_loop


@asynccontextmanager
async def lifespan(_: FastAPI):
    task = asyncio.create_task(scheduler_loop()) if settings.scheduler_enabled else None
    yield
    if task is not None:
        task.cancel()


app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    description="SpendWise personal finance API.",
    lifespan=lifespan,
)

# Added before CORS so CORS stays outermost and 503 "busy" responses still carry CORS headers.
app.add_middleware(
    ConcurrencyLimitMiddleware,
    limit=settings.request_concurrency,
    queue_timeout=settings.request_queue_timeout_seconds,
)
app.add_exception_handler(PoolTimeoutError, pool_timeout_handler)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    # Idempotency-Key: sent when adding transactions (form and assistant cards) so a double submit saves once.
    allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    expose_headers=["Content-Disposition"],
)

API_PREFIX = "/api"
for module in (auth, categories, transactions, tags, budgets, goals, dashboard, reports, forecast, ai, guide, imports):
    app.include_router(module.router, prefix=API_PREFIX)


@app.get("/api/health", tags=["health"])
def health(db: DbSession) -> dict[str, str]:
    try:
        db.execute(text("SELECT 1"))
    except Exception as exc:  # pragma: no cover - depends on infrastructure
        raise HTTPException(status_code=503, detail="Database unavailable") from exc
    return {"status": "ok", "database": "ok"}
