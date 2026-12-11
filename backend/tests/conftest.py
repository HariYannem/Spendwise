"""Test configuration.

Tests run against a REAL PostgreSQL database given by TEST_DATABASE_URL (from the
environment or backend/.env). Every table in that database is dropped and
recreated at the start of the run, so never point it at your real data.
"""

import os
from collections.abc import Callable, Generator
from pathlib import Path

import pytest
from dotenv import dotenv_values

BACKEND_DIR = Path(__file__).resolve().parent.parent
_env_file = dotenv_values(BACKEND_DIR / ".env")

_test_url = os.environ.get("TEST_DATABASE_URL") or _env_file.get("TEST_DATABASE_URL")
if not _test_url:
    pytest.exit(
        "TEST_DATABASE_URL is not set. Create a separate PostgreSQL database for tests "
        "and add TEST_DATABASE_URL to backend/.env.",
        returncode=2,
    )

_main_url = os.environ.get("DATABASE_URL") or _env_file.get("DATABASE_URL")
if _main_url and _main_url.strip() == _test_url.strip():
    pytest.exit("TEST_DATABASE_URL must be different from DATABASE_URL (tests drop all tables).", returncode=2)

# Point the application at the test database BEFORE any app module is imported.
os.environ["DATABASE_URL"] = _test_url
os.environ.setdefault("JWT_SECRET_KEY", "test-only-secret-key-that-is-long-enough-1234567890")
os.environ["SCHEDULER_ENABLED"] = "false"  # no background jobs during tests
os.environ["MONTHLY_REVIEW_AI_SUMMARY"] = "false"  # never call a real model
os.environ["ALERT_AI_SUMMARY"] = "false"
if (os.environ["JWT_SECRET_KEY"]).startswith("CHANGE_ME"):
    os.environ["JWT_SECRET_KEY"] = "test-only-secret-key-that-is-long-enough-1234567890"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import delete  # noqa: E402

import app.models  # noqa: E402,F401
from app.db.base import Base  # noqa: E402
from app.db.seed import seed_system_categories  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Budget, BudgetAlert, Category, MonthlyReviewSent, NotificationSent, SavingsGoal, Tag, Transaction, User  # noqa: E402
from app.models.tag import transaction_tags  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _create_schema() -> Generator[None, None, None]:
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    with SessionLocal() as db:
        seed_system_categories(db)
    yield
    engine.dispose()


@pytest.fixture(autouse=True)
def _no_real_ai_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """Never call a real LLM (Ollama or Claude) from tests, whatever backend/.env says.

    AI tests install a fake provider with the ``fake_ai`` fixture instead.
    """
    from app.core.config import settings
    from app.services.ai import client as ai_client

    monkeypatch.setattr(ai_client, "get_provider", lambda: None)
    # Whatever backend/.env says, tests start with the built-in assistant; agent tests opt in.
    monkeypatch.setattr(settings, "ai_assistant_mode", "rules")


@pytest.fixture
def fake_ai(monkeypatch: pytest.MonkeyPatch):
    """Install a fake LLM provider (used by receipt scanning); queue replies with ``fake_ai.reply(...)``."""
    from app.services.ai import client as ai_client
    from tests.fakes import FakeProvider

    fake = FakeProvider()
    monkeypatch.setattr(ai_client, "get_provider", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def _fresh_category_models():
    """Our own category model is cached per user; start each test from scratch."""
    from app.services.ml.category_model import clear_cache

    clear_cache()


@pytest.fixture(autouse=True)
def sent_emails(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """Never send real email from tests; every email is collected here instead."""
    import app.services.budget_alerts as budget_alerts
    import app.services.monthly_review as monthly_review
    import app.services.notify as notify
    import app.services.recurring as recurring

    outbox: list[dict] = []

    def capture(to: str, subject: str, body: str) -> None:
        outbox.append({"to": to, "subject": subject, "body": body})

    monkeypatch.setattr(budget_alerts, "send_email", capture)
    monkeypatch.setattr(monthly_review, "send_email", capture)
    monkeypatch.setattr(notify, "send_email", capture)
    monkeypatch.setattr(recurring, "send_email", capture)
    return outbox


@pytest.fixture(autouse=True)
def _clean_tables() -> Generator[None, None, None]:
    yield
    with SessionLocal() as db:
        db.execute(delete(BudgetAlert))
        db.execute(delete(MonthlyReviewSent))
        db.execute(delete(NotificationSent))
        db.execute(delete(transaction_tags))
        db.execute(delete(Transaction))
        db.execute(delete(Tag))
        db.execute(delete(Budget))
        db.execute(delete(SavingsGoal))
        db.execute(delete(Category).where(Category.is_system.is_(False)))
        db.execute(delete(User))
        db.commit()


@pytest.fixture
def client() -> Generator[TestClient, None, None]:
    with TestClient(app) as c:
        yield c


@pytest.fixture
def register_user(client: TestClient) -> Callable[..., dict[str, str]]:
    """Factory: registers a user and returns Authorization headers."""

    def _register(
        email: str = "alice@example.com", password: str = "Password123", name: str = "Alice"
    ) -> dict[str, str]:
        resp = client.post("/api/auth/register", json={"name": name, "email": email, "password": password})
        assert resp.status_code == 201, resp.text
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    return _register


@pytest.fixture
def auth_headers(register_user) -> dict[str, str]:
    return register_user()


@pytest.fixture
def other_headers(register_user) -> dict[str, str]:
    return register_user(email="bob@example.com", name="Bob")


@pytest.fixture
def categories(client: TestClient, auth_headers) -> dict[str, dict]:
    """System categories keyed by name."""
    resp = client.get("/api/categories", headers=auth_headers)
    assert resp.status_code == 200
    return {c["name"]: c for c in resp.json()}


@pytest.fixture
def create_tx(client: TestClient):
    def _create(headers: dict[str, str], category_id: str, **overrides) -> dict:
        body = {
            "category_id": category_id,
            "description": "Test transaction",
            "amount": "100.00",
            "transaction_type": "expense",
            "transaction_date": "2026-11-05",
        }
        body.update(overrides)
        resp = client.post("/api/transactions", json=body, headers=headers)
        assert resp.status_code == 201, resp.text
        return resp.json()

    return _create
