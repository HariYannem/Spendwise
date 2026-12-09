"""Overload behaviour found by the stress tests: no pool-timeout 500s, no connection held during Argon2."""

import asyncio

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

import app.api.routes.auth as auth_routes
from app.core.concurrency import ConcurrencyLimitMiddleware
from app.db.session import engine
from app.main import app as spendwise_app


def test_pool_timeout_returns_503_with_retry_after():
    @spendwise_app.get("/api/_test/pool-timeout")
    def _boom() -> None:
        raise PoolTimeoutError("QueuePool limit of size 5 overflow 5 reached")

    try:
        with TestClient(spendwise_app, raise_server_exceptions=False) as c:
            resp = c.get("/api/_test/pool-timeout")
    finally:
        spendwise_app.router.routes.pop()
    assert resp.status_code == 503
    assert resp.headers["retry-after"] == "2"


def test_requests_over_the_limit_wait_then_get_503():
    started, release = asyncio.Event(), asyncio.Event()
    app = FastAPI()

    @app.get("/slow")
    async def slow() -> dict:
        started.set()
        await release.wait()
        return {"ok": True}

    @app.get("/fast")
    async def fast() -> dict:
        return {"ok": True}

    async def scenario() -> tuple[int, int]:
        import httpx

        limited = ConcurrencyLimitMiddleware(app, limit=1, queue_timeout=0.2)
        transport = httpx.ASGITransport(app=limited)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            first = asyncio.create_task(c.get("/slow"))
            await started.wait()
            queued = await c.get("/fast")  # only slot is busy for longer than the queue timeout
            release.set()
            return (await first).status_code, queued.status_code

    first_status, queued_status = asyncio.run(scenario())
    assert first_status == 200
    assert queued_status == 503


def test_login_releases_db_connection_during_password_check(client, register_user, monkeypatch):
    register_user(email="pool@example.com", password="Password123")
    checked_out_during_verify = []
    real_verify = auth_routes.verify_password

    def spy(password: str, password_hash: str) -> bool:
        checked_out_during_verify.append(engine.pool.checkedout())
        return real_verify(password, password_hash)

    monkeypatch.setattr(auth_routes, "verify_password", spy)
    resp = client.post("/api/auth/login", json={"email": "pool@example.com", "password": "Password123"})
    assert resp.status_code == 200
    assert resp.json()["user"]["email"] == "pool@example.com"
    assert checked_out_during_verify == [0]


def test_register_hashes_before_holding_a_connection(client, monkeypatch):
    checked_out_during_hash = []
    real_hash = auth_routes.hash_password

    def spy(password: str) -> str:
        checked_out_during_hash.append(engine.pool.checkedout())
        return real_hash(password)

    monkeypatch.setattr(auth_routes, "hash_password", spy)
    resp = client.post(
        "/api/auth/register", json={"name": "P", "email": "p@example.com", "password": "Password123"}
    )
    assert resp.status_code == 201
    assert checked_out_during_hash == [0]


def test_change_password_still_saves_after_releasing_connection(client, register_user):
    headers = register_user(email="cp@example.com", password="Password123")
    resp = client.post(
        "/api/auth/change-password",
        json={"current_password": "Password123", "new_password": "NewPassword456"},
        headers=headers,
    )
    assert resp.status_code == 204
    ok = client.post("/api/auth/login", json={"email": "cp@example.com", "password": "NewPassword456"})
    assert ok.status_code == 200
    old = client.post("/api/auth/login", json={"email": "cp@example.com", "password": "Password123"})
    assert old.status_code == 401


def test_browser_may_send_the_idempotency_key_header(client):
    """CORS preflight: without this, browsers block every add-transaction request."""
    resp = client.options(
        "/api/transactions",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST",
                 "Access-Control-Request-Headers": "authorization,content-type,idempotency-key"},
    )
    assert resp.status_code == 200
    assert "idempotency-key" in resp.headers["access-control-allow-headers"].lower()
