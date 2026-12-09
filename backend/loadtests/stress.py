"""SpendWise stress test: every feature, at rising numbers of concurrent users.

Runs against a SpendWise API that is already running (it does not start one). Each virtual
user is a real account that registers, gets some transaction history, and then repeatedly
uses the app. Concurrency goes up in stages so you can see where each feature starts to
slow down or fail.

Two modes:
  isolated (default)  each feature is loaded on its own, stage by stage, so you can see
                      which feature breaks first and at how many users.
  mixed               all features at once, weighted like real use.

Examples (run from backend/):
  python loadtests/stress.py --base-url http://127.0.0.1:8000
  python loadtests/stress.py --stages 10,25,50,100 --stage-seconds 60
  python loadtests/stress.py --mode mixed --stages 20,50,100,200
  python loadtests/stress.py --features dashboard,reports --seed-tx 300

Every account it creates has an e-mail ending in @loadtest.example.com. Remove them afterwards
with loadtests/cleanup.py.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import random
import statistics
import string
import sys
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urlparse

import httpx

EMAIL_DOMAIN = "loadtest.example.com"  # reserved domain (RFC 2606); ".invalid" fails email validation
PASSWORD = "Stress-test-1234"

SEARCH_WORDS = ["coffee", "rent", "uber", "grocer", "salary", "netflix", "fuel", "zz-no-match"]
DESCRIPTIONS = [
    ("Coffee at Blue Tokai", "expense"), ("Grocery run BigBasket", "expense"),
    ("Uber to office", "expense"), ("Monthly rent", "expense"), ("Netflix subscription", "expense"),
    ("Fuel HP petrol pump", "expense"), ("Dinner with friends", "expense"),
    ("Electricity bill", "expense"), ("Salary credit", "income"), ("Freelance payment", "income"),
]
QUICK_ADD = [
    "spent 250 on coffee yesterday", "paid 1200 for groceries by card", "uber 340 today",
    "got salary 85000", "netflix 649 upi", "rent 18000 on the 1st",
]
CHAT_QUESTIONS = [
    "How much did I spend this month?", "What is my biggest spending category?",
    "Am I over budget anywhere?", "How are my savings goals doing?", "How do I set a budget?",
]
GUIDE_QUESTIONS = [
    "How do I add a transaction?", "How do budgets work?", "Can I export a report?",
    "How do I scan a receipt?", "What is quick add?",
]

# Feature groups match the rows of the test-coverage table.
FEATURES = {
    "add_transaction": "Add a transaction",
    "transactions": "Transaction list, search, edit, delete",
    "auth": "Register and log in",
    "budgets": "Budgets",
    "goals_categories": "Savings goals and categories",
    "goals": "Savings goals",
    "dashboard": "Dashboard",
    "reports": "Reports and CSV export",
    "smart": "Forecast, insights, assistant, quick add",
    "receipts": "Receipt scanning (optional)",
}


# --------------------------------------------------------------------------- stats


@dataclass
class EndpointStats:
    latencies_ms: list[float] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    @property
    def count(self) -> int:
        return len(self.latencies_ms) + sum(self.errors.values())

    @property
    def error_count(self) -> int:
        return sum(self.errors.values())


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, math.ceil(pct / 100 * len(ordered)) - 1))
    return ordered[k]


class Recorder:
    """Collects timings per endpoint for one stage."""

    def __init__(self) -> None:
        self.endpoints: dict[str, EndpointStats] = defaultdict(EndpointStats)
        self.started = time.perf_counter()
        self.wall_start = datetime.now().strftime("%H:%M:%S")  # to line up with monitor.py samples
        self.ended: float | None = None

    def ok(self, name: str, ms: float) -> None:
        self.endpoints[name].latencies_ms.append(ms)

    def fail(self, name: str, reason: str) -> None:
        self.endpoints[name].errors[reason] += 1

    def summary(self) -> dict:
        elapsed = (self.ended or time.perf_counter()) - self.started
        all_ok = [ms for s in self.endpoints.values() for ms in s.latencies_ms]
        total = sum(s.count for s in self.endpoints.values())
        errors = sum(s.error_count for s in self.endpoints.values())
        return {
            "start": self.wall_start,
            "end": datetime.now().strftime("%H:%M:%S"),
            "seconds": round(elapsed, 1),
            "requests": total,
            "errors": errors,
            "error_rate": round(errors / total, 4) if total else 0.0,
            "rps": round(total / elapsed, 1) if elapsed else 0.0,
            "p50_ms": round(percentile(all_ok, 50), 1),
            "p95_ms": round(percentile(all_ok, 95), 1),
            "p99_ms": round(percentile(all_ok, 99), 1),
            "max_ms": round(max(all_ok), 1) if all_ok else 0.0,
            "endpoints": {
                name: {
                    "requests": s.count,
                    "errors": s.error_count,
                    "error_rate": round(s.error_count / s.count, 4) if s.count else 0.0,
                    "p50_ms": round(percentile(s.latencies_ms, 50), 1),
                    "p95_ms": round(percentile(s.latencies_ms, 95), 1),
                    "p99_ms": round(percentile(s.latencies_ms, 99), 1),
                    "max_ms": round(max(s.latencies_ms), 1) if s.latencies_ms else 0.0,
                    "mean_ms": round(statistics.fmean(s.latencies_ms), 1) if s.latencies_ms else 0.0,
                    "error_types": dict(s.errors),
                }
                for name, s in sorted(self.endpoints.items())
            },
        }


# --------------------------------------------------------------------------- virtual user


@dataclass
class VUser:
    email: str
    token: str = ""
    expense_cats: list[str] = field(default_factory=list)
    income_cats: list[str] = field(default_factory=list)
    tx_ids: list[str] = field(default_factory=list)
    goal_ids: list[str] = field(default_factory=list)
    budget_ids: list[str] = field(default_factory=list)
    own_categories: int = 0

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


class Api:
    """Thin wrapper that times every call and records it under a readable name."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.rec = Recorder()

    async def call(
        self, name: str, method: str, path: str, *, expect: tuple[int, ...] = (200, 201, 204), **kwargs
    ) -> httpx.Response | None:
        start = time.perf_counter()
        try:
            resp = await self.client.request(method, path, **kwargs)
        except httpx.TimeoutException:
            self.rec.fail(name, "timeout")
            return None
        except httpx.TransportError as exc:
            self.rec.fail(name, f"connection:{type(exc).__name__}")
            return None
        ms = (time.perf_counter() - start) * 1000
        if resp.status_code in expect:
            self.rec.ok(name, ms)
            return resp
        self.rec.fail(name, f"http_{resp.status_code}")
        return None


def month_str(d: date) -> str:
    return d.strftime("%Y-%m")


def random_past_date(days_back: int = 180) -> str:
    return (date.today() - timedelta(days=random.randint(0, days_back))).isoformat()


def tx_payload(u: VUser, days_back: int = 180) -> dict:
    desc, ttype = random.choice(DESCRIPTIONS)
    cats = u.expense_cats if ttype == "expense" else u.income_cats
    amount = random.uniform(20000, 90000) if ttype == "income" else random.uniform(20, 5000)
    return {
        "category_id": random.choice(cats),
        "description": f"{desc} #{random.randint(1, 9999)}",
        "amount": f"{amount:.2f}",
        "transaction_type": ttype,
        "transaction_date": random_past_date(days_back),
        "payment_method": random.choice(["cash", "upi", "debit_card", "credit_card", "net_banking", None]),
        "notes": random.choice([None, "stress test", "weekly"]),
    }


def make_pdf(lines: list[str]) -> bytes:
    """A minimal one-page PDF with real text (same as tests/test_receipt_reader.py)."""
    content = "BT /F1 12 Tf 50 750 Td 14 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


RECEIPT_PDF = make_pdf(
    ["FRESH MART SUPERMARKET", f"Date: {date.today():%d/%m/%Y}", "Milk 2 x 30.00", "Grand Total Rs. 854.70"]
)


# --------------------------------------------------------------------------- tasks
# Each task is one user action. Names are "feature.action" so the report groups them.

Task = Callable[[Api, VUser], Awaitable[None]]


async def t_tx_create(api: Api, u: VUser) -> None:
    r = await api.call(
        "add_transaction.create", "POST", "/api/transactions", json=tx_payload(u, 30),
        headers={**u.headers, "Idempotency-Key": str(uuid.uuid4())},
    )
    if r is not None:
        u.tx_ids.append(r.json()["id"])


async def t_tx_retry_same_key(api: Api, u: VUser) -> None:
    """Double-submit: the same Idempotency-Key sent twice at once must create one row."""
    key, payload = str(uuid.uuid4()), tx_payload(u, 30)
    hdrs = {**u.headers, "Idempotency-Key": key}
    results = await asyncio.gather(
        api.call("add_transaction.double_submit", "POST", "/api/transactions", json=payload, headers=hdrs),
        api.call("add_transaction.double_submit", "POST", "/api/transactions", json=payload, headers=hdrs),
    )
    ids = {r.json()["id"] for r in results if r is not None}
    if len(ids) > 1:
        api.rec.fail("add_transaction.double_submit", "duplicate_created")
    u.tx_ids.extend(ids)


async def t_tx_list(api: Api, u: VUser) -> None:
    params = {"page": random.randint(1, 3), "page_size": random.choice([20, 50, 100])}
    await api.call("transactions.list", "GET", "/api/transactions", params=params, headers=u.headers)


async def t_tx_search(api: Api, u: VUser) -> None:
    params: dict = {"search": random.choice(SEARCH_WORDS), "sort_by": random.choice(["amount", "transaction_date"])}
    if random.random() < 0.5:
        params["transaction_type"] = random.choice(["income", "expense"])
    if random.random() < 0.5:
        params["start_date"] = random_past_date(180)
        params["end_date"] = date.today().isoformat()
    if random.random() < 0.3:
        params["min_amount"] = "100"
    await api.call("transactions.search", "GET", "/api/transactions", params=params, headers=u.headers)


async def t_tx_get(api: Api, u: VUser) -> None:
    if u.tx_ids:
        await api.call("transactions.get", "GET", f"/api/transactions/{random.choice(u.tx_ids)}", headers=u.headers)


async def t_tx_edit(api: Api, u: VUser) -> None:
    if u.tx_ids:
        body = {"amount": f"{random.uniform(10, 3000):.2f}", "notes": f"edited {random.randint(1, 999)}"}
        await api.call("transactions.edit", "PATCH", f"/api/transactions/{random.choice(u.tx_ids)}",
                       json=body, headers=u.headers)


async def t_tx_delete(api: Api, u: VUser) -> None:
    if len(u.tx_ids) > 20:  # keep history so the read endpoints still have data
        tx_id = u.tx_ids.pop(random.randrange(len(u.tx_ids)))
        await api.call("transactions.delete", "DELETE", f"/api/transactions/{tx_id}", headers=u.headers)


async def t_login(api: Api, u: VUser) -> None:
    r = await api.call("auth.login", "POST", "/api/auth/login", json={"email": u.email, "password": PASSWORD})
    if r is not None:
        u.token = r.json()["access_token"]


async def t_login_wrong_password(api: Api, u: VUser) -> None:
    await api.call("auth.login_wrong_password", "POST", "/api/auth/login",
                   json={"email": u.email, "password": "Wrong-pass-999"}, expect=(401,))


async def t_register(api: Api, u: VUser) -> None:
    email = f"stress-{uuid.uuid4().hex[:12]}@{EMAIL_DOMAIN}"
    await api.call("auth.register", "POST", "/api/auth/register",
                   json={"name": "Stress Extra", "email": email, "password": PASSWORD})


async def t_me(api: Api, u: VUser) -> None:
    await api.call("auth.me", "GET", "/api/auth/me", headers=u.headers)


async def t_budgets_list(api: Api, u: VUser) -> None:
    await api.call("budgets.list", "GET", "/api/budgets", params={"month": month_str(date.today())}, headers=u.headers)


async def t_budgets_suggestions(api: Api, u: VUser) -> None:
    await api.call("budgets.suggestions", "GET", "/api/budgets/suggestions",
                   params={"month": month_str(date.today())}, headers=u.headers)


async def t_budgets_apply(api: Api, u: VUser) -> None:
    cats = random.sample(u.expense_cats, k=min(4, len(u.expense_cats)))
    body = {"month": month_str(date.today()),
            "items": [{"category_id": c, "amount": f"{random.randint(2, 30) * 500}.00"} for c in cats]}
    await api.call("budgets.apply_suggestions", "POST", "/api/budgets/apply-suggestions", json=body, headers=u.headers)


async def t_budgets_copy(api: Api, u: VUser) -> None:
    await api.call("budgets.copy_previous", "POST", "/api/budgets/copy-previous",
                   params={"month": month_str(date.today())}, headers=u.headers)


async def t_budgets_edit(api: Api, u: VUser) -> None:
    if not u.budget_ids:
        r = await api.call("budgets.list", "GET", "/api/budgets", params={"month": month_str(date.today())},
                           headers=u.headers)
        if r is not None:
            u.budget_ids = [b["id"] for b in r.json()["budgets"]]
    if u.budget_ids:
        await api.call("budgets.edit", "PATCH", f"/api/budgets/{random.choice(u.budget_ids)}",
                       json={"alert_threshold": random.randint(50, 95)}, headers=u.headers)


async def t_goals_list(api: Api, u: VUser) -> None:
    await api.call("goals.list", "GET", "/api/goals", headers=u.headers)


async def t_goals_create(api: Api, u: VUser) -> None:
    if len(u.goal_ids) >= 8:
        return await t_goals_contribute(api, u)
    body = {"name": f"Goal {random.randint(1, 99999)}", "target_amount": f"{random.randint(10, 500) * 1000}.00",
            "target_date": (date.today() + timedelta(days=random.randint(60, 700))).isoformat()}
    r = await api.call("goals.create", "POST", "/api/goals", json=body, headers=u.headers)
    if r is not None:
        u.goal_ids.append(r.json()["id"])


async def t_goals_contribute(api: Api, u: VUser) -> None:
    if u.goal_ids:
        await api.call("goals.contribute", "POST", f"/api/goals/{random.choice(u.goal_ids)}/contribute",
                       json={"amount": f"{random.randint(1, 50) * 100}.00", "action": "deposit"}, headers=u.headers)


async def t_goals_get(api: Api, u: VUser) -> None:
    if u.goal_ids:
        await api.call("goals.get", "GET", f"/api/goals/{random.choice(u.goal_ids)}", headers=u.headers)


async def t_goals_edit(api: Api, u: VUser) -> None:
    if u.goal_ids:
        body = {"notes": f"updated {random.randint(1, 999)}",
                "target_date": (date.today() + timedelta(days=random.randint(60, 900))).isoformat()}
        await api.call("goals.edit", "PATCH", f"/api/goals/{random.choice(u.goal_ids)}", json=body, headers=u.headers)


async def t_categories_list(api: Api, u: VUser) -> None:
    await api.call("categories.list", "GET", "/api/categories", headers=u.headers)


async def t_categories_create(api: Api, u: VUser) -> None:
    if u.own_categories >= 10:
        return await t_categories_list(api, u)
    name = "Stress " + "".join(random.choices(string.ascii_lowercase, k=8))
    r = await api.call("categories.create", "POST", "/api/categories",
                       json={"name": name, "transaction_type": "expense"}, headers=u.headers)
    if r is not None:
        u.own_categories += 1


async def t_dashboard(api: Api, u: VUser) -> None:
    await api.call("dashboard.get", "GET", "/api/dashboard", params={"month": month_str(date.today())},
                   headers=u.headers)


async def t_dashboard_past(api: Api, u: VUser) -> None:
    m = date.today().replace(day=1) - timedelta(days=random.randint(1, 330))
    await api.call("dashboard.past_month", "GET", "/api/dashboard", params={"month": month_str(m)}, headers=u.headers)


async def t_report(api: Api, u: VUser) -> None:
    m = date.today().replace(day=1) - timedelta(days=random.randint(0, 330))
    await api.call("reports.monthly", "GET", "/api/reports/monthly", params={"month": month_str(m)}, headers=u.headers)


async def t_report_csv(api: Api, u: VUser) -> None:
    m = date.today().replace(day=1) - timedelta(days=random.randint(0, 330))
    await api.call("reports.csv_export", "GET", "/api/reports/monthly/export", params={"month": month_str(m)},
                   headers=u.headers)


async def t_forecast(api: Api, u: VUser) -> None:
    await api.call("smart.forecast", "GET", "/api/forecast", headers=u.headers)


async def t_insights(api: Api, u: VUser) -> None:
    await api.call("smart.insights", "GET", "/api/ai/insights", params={"month": month_str(date.today())},
                   headers=u.headers)


async def t_chat(api: Api, u: VUser) -> None:
    body = {"messages": [{"role": "user", "content": random.choice(CHAT_QUESTIONS)}]}
    await api.call("smart.assistant_chat", "POST", "/api/ai/chat", json=body, headers=u.headers)


async def t_quick_add(api: Api, u: VUser) -> None:
    await api.call("smart.quick_add_parse", "POST", "/api/ai/parse", json={"text": random.choice(QUICK_ADD)},
                   headers=u.headers)


async def t_categorize(api: Api, u: VUser) -> None:
    desc, ttype = random.choice(DESCRIPTIONS)
    await api.call("smart.categorize", "POST", "/api/ai/categorize",
                   json={"description": desc, "transaction_type": ttype}, headers=u.headers)


async def t_guide_ask(api: Api, u: VUser) -> None:
    await api.call("smart.guide_ask", "POST", "/api/guide/ask", json={"question": random.choice(GUIDE_QUESTIONS)},
                   headers=u.headers)


async def t_receipt(api: Api, u: VUser) -> None:
    await api.call("receipts.scan_pdf", "POST", "/api/ai/receipt",
                   files={"file": ("receipt.pdf", RECEIPT_PDF, "application/pdf")}, headers=u.headers)


# Weighted task lists per feature. Weights are relative within a feature.
FEATURE_TASKS: dict[str, list[tuple[Task, int]]] = {
    "add_transaction": [(t_tx_create, 9), (t_tx_retry_same_key, 1)],
    "transactions": [(t_tx_list, 4), (t_tx_search, 4), (t_tx_get, 2), (t_tx_edit, 2), (t_tx_create, 2),
                     (t_tx_delete, 1)],
    "auth": [(t_login, 6), (t_me, 3), (t_login_wrong_password, 1), (t_register, 1)],
    "budgets": [(t_budgets_list, 5), (t_budgets_suggestions, 2), (t_budgets_apply, 1), (t_budgets_copy, 1),
                (t_budgets_edit, 1)],
    "goals_categories": [(t_goals_list, 4), (t_categories_list, 4), (t_goals_contribute, 2), (t_goals_create, 1),
                         (t_categories_create, 1)],
    "goals": [(t_goals_list, 4), (t_goals_get, 2), (t_goals_contribute, 3), (t_goals_edit, 1), (t_goals_create, 1)],
    "dashboard": [(t_dashboard, 4), (t_dashboard_past, 1)],
    "reports": [(t_report, 3), (t_report_csv, 2)],
    "smart": [(t_forecast, 2), (t_insights, 2), (t_chat, 2), (t_quick_add, 2), (t_categorize, 2), (t_guide_ask, 1)],
    "receipts": [(t_receipt, 1)],
}

# How often each feature is used in mixed mode (roughly a real session).
MIXED_WEIGHTS = {
    "dashboard": 20, "transactions": 25, "add_transaction": 15, "budgets": 10, "goals_categories": 6,
    "reports": 5, "smart": 12, "auth": 5, "receipts": 2, "goals": 6,
}


def pick(tasks: list[tuple[Task, int]]) -> Task:
    return random.choices([t for t, _ in tasks], weights=[w for _, w in tasks])[0]


# --------------------------------------------------------------------------- setup


async def create_user(api: Api, i: int, run_id: str, seed_tx: int) -> VUser | None:
    u = VUser(email=f"stress-{run_id}-{i}@{EMAIL_DOMAIN}")
    r = await api.call("setup.register", "POST", "/api/auth/register",
                       json={"name": f"Stress User {i}", "email": u.email, "password": PASSWORD})
    if r is None:
        return None
    u.token = r.json()["access_token"]
    r = await api.call("setup.categories", "GET", "/api/categories", headers=u.headers)
    if r is None:
        return None
    for c in r.json():
        (u.expense_cats if c["transaction_type"] == "expense" else u.income_cats).append(c["id"])
    if not u.expense_cats or not u.income_cats:
        return None
    for _ in range(seed_tx):  # about six months of history so reads have real work to do
        r = await api.call("setup.seed_transaction", "POST", "/api/transactions", json=tx_payload(u), headers=u.headers)
        if r is not None:
            u.tx_ids.append(r.json()["id"])
    for _ in range(2):
        await t_goals_create(api, u)
    return u


async def setup_users(client: httpx.AsyncClient, n: int, seed_tx: int, parallel: int) -> tuple[list[VUser], dict]:
    api = Api(client)
    run_id = uuid.uuid4().hex[:8]
    sem = asyncio.Semaphore(parallel)

    async def one(i: int) -> VUser | None:
        async with sem:
            return await create_user(api, i, run_id, seed_tx)

    print(f"Setting up {n} users with {seed_tx} transactions each ({parallel} at a time)...", flush=True)
    users = [u for u in await asyncio.gather(*(one(i) for i in range(n))) if u is not None]
    api.rec.ended = time.perf_counter()
    return users, api.rec.summary()


async def login_seeded_user(api: Api, i: int) -> VUser | None:
    """Log in as a user created by seed_data.py and load the ids the tasks need."""
    u = VUser(email=f"stress-seed-{i}@{EMAIL_DOMAIN}")
    r = await api.call("setup.login", "POST", "/api/auth/login", json={"email": u.email, "password": PASSWORD})
    if r is None:
        return None
    u.token = r.json()["access_token"]
    r = await api.call("setup.categories", "GET", "/api/categories", headers=u.headers)
    if r is None:
        return None
    for c in r.json():
        (u.expense_cats if c["transaction_type"] == "expense" else u.income_cats).append(c["id"])
    r = await api.call("setup.goals", "GET", "/api/goals", headers=u.headers)
    if r is not None:
        u.goal_ids = [g["id"] for g in r.json()]
    r = await api.call("setup.transactions", "GET", "/api/transactions", params={"page_size": 100},
                       headers=u.headers)
    if r is not None:
        u.tx_ids = [t["id"] for t in r.json()["items"]]
    return u


async def setup_seeded_users(client: httpx.AsyncClient, n: int, parallel: int) -> tuple[list[VUser], dict]:
    api = Api(client)
    sem = asyncio.Semaphore(parallel)

    async def one(i: int) -> VUser | None:
        async with sem:
            return await login_seeded_user(api, i)

    print(f"Logging in {n} pre-loaded users from seed_data.py ({parallel} at a time)...", flush=True)
    users = [u for u in await asyncio.gather(*(one(i) for i in range(n))) if u is not None]
    api.rec.ended = time.perf_counter()
    return users, api.rec.summary()


# --------------------------------------------------------------------------- stage runner


async def run_stage(
    client: httpx.AsyncClient, users: list[VUser], concurrency: int, seconds: float,
    tasks_for_user: Callable[[], Task], think: tuple[float, float],
) -> dict:
    api = Api(client)
    deadline = time.perf_counter() + seconds

    async def worker(u: VUser) -> None:
        await asyncio.sleep(random.uniform(0, min(2.0, seconds / 10)))  # spread the start
        while time.perf_counter() < deadline:
            try:
                await pick_and_run(api, u)
            except Exception as exc:  # a bug in a task must not stop the run
                api.rec.fail("runner", f"exception:{type(exc).__name__}")
            if think[1] > 0:
                await asyncio.sleep(random.uniform(*think))

    async def pick_and_run(a: Api, u: VUser) -> None:
        await tasks_for_user()(a, u)

    # Several workers can share one account when concurrency > users.
    await asyncio.gather(*(worker(users[i % len(users)]) for i in range(concurrency)))
    api.rec.ended = time.perf_counter()
    return api.rec.summary()


def stage_verdict(s: dict, max_error_rate: float, max_p95_ms: float) -> str:
    if s["requests"] == 0:
        return "NO DATA"
    if s["error_rate"] > max_error_rate:
        return "FAIL (errors)"
    if s["p95_ms"] > max_p95_ms:
        return "FAIL (slow)"
    return "PASS"


# --------------------------------------------------------------------------- reporting


def print_stage(label: str, conc: int, s: dict, verdict: str) -> None:
    print(f"  {label:<18} users={conc:<5} req={s['requests']:<7} rps={s['rps']:<8} "
          f"err={s['error_rate'] * 100:5.1f}%  p50={s['p50_ms']:<7} p95={s['p95_ms']:<8} "
          f"p99={s['p99_ms']:<8} -> {verdict}", flush=True)
    for name, e in s["endpoints"].items():
        if e["errors"]:
            print(f"      ! {name}: {e['errors']} errors {e['error_types']}", flush=True)


def write_markdown(path: Path, meta: dict, results: list[dict]) -> None:
    lines = [
        "# SpendWise stress test results", "",
        f"- Run at: {meta['started']}",
        f"- Target: {meta['base_url']}",
        f"- Mode: {meta['mode']}; stages: {meta['stages']} users; {meta['stage_seconds']}s per stage",
        f"- Users: {meta['users_ready']} accounts, {meta['seed_tx']} seeded transactions each",
        f"- Pass rule: error rate <= {meta['max_error_rate'] * 100:.1f}% and p95 <= {meta['max_p95_ms']:.0f} ms",
        "",
        "## Breaking point by feature", "",
        "| Feature | Highest passing load | First failing load | Why |",
        "|---|---|---|---|",
    ]
    by_feature: dict[str, list[dict]] = defaultdict(list)
    for r in results:
        by_feature[r["feature"]].append(r)
    for feat, rows in by_feature.items():
        passing = [r["users"] for r in rows if r["verdict"] == "PASS"]
        failing = next((r for r in rows if r["verdict"] != "PASS"), None)
        lines.append(
            f"| {FEATURES.get(feat, feat)} | {max(passing) if passing else 'none'} users | "
            f"{str(failing['users']) + ' users' if failing else 'did not fail'} | "
            f"{failing['verdict'] if failing else '-'} |"
        )
    lines += ["", "## Every stage", "",
              "| Feature | Users | Requests | Req/s | Errors | p50 ms | p95 ms | p99 ms | Max ms | Result |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        s = r["summary"]
        lines.append(f"| {FEATURES.get(r['feature'], r['feature'])} | {r['users']} | {s['requests']} | {s['rps']} | "
                     f"{s['error_rate'] * 100:.1f}% | {s['p50_ms']} | {s['p95_ms']} | {s['p99_ms']} | "
                     f"{s['max_ms']} | {r['verdict']} |")
    lines += ["", "## Endpoints at each stage", "",
              "| Feature | Users | Endpoint | Requests | Errors | p50 ms | p95 ms | p99 ms | Error types |",
              "|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        for name, e in r["summary"]["endpoints"].items():
            types = ", ".join(f"{k}: {v}" for k, v in e["error_types"].items()) or "-"
            lines.append(f"| {FEATURES.get(r['feature'], r['feature'])} | {r['users']} | `{name}` | {e['requests']} | "
                         f"{e['errors']} | {e['p50_ms']} | {e['p95_ms']} | {e['p99_ms']} | {types} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# --------------------------------------------------------------------------- main


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Stress test every SpendWise feature.")
    p.add_argument("--base-url", default="http://127.0.0.1:8000")
    p.add_argument("--mode", choices=["isolated", "mixed"], default="isolated")
    p.add_argument("--features", default="all",
                   help=f"Comma list, or 'all'. Choices: {', '.join(FEATURES)}")
    p.add_argument("--stages", default="5,10,25,50", help="Concurrent users per stage, e.g. 10,25,50,100")
    p.add_argument("--stage-seconds", type=float, default=30)
    p.add_argument("--users", type=int, default=0,
                   help="Accounts to create (default: largest stage, capped at 200; extra workers share accounts)")
    p.add_argument("--seed-tx", type=int, default=60, help="Transactions created per account before the test")
    p.add_argument("--seeded-users", type=int, default=0,
                   help="Log in as N users loaded by seed_data.py instead of registering new ones")
    p.add_argument("--setup-parallel", type=int, default=10, help="Accounts set up at the same time")
    p.add_argument("--think-min", type=float, default=0.0, help="Pause between a user's actions (seconds)")
    p.add_argument("--think-max", type=float, default=0.0)
    p.add_argument("--timeout", type=float, default=30.0, help="Per-request timeout in seconds")
    p.add_argument("--max-error-rate", type=float, default=0.01)
    p.add_argument("--max-p95-ms", type=float, default=1000)
    p.add_argument("--receipts", action="store_true",
                   help="Include receipt scanning. Off by default: with AI_PROVIDER=anthropic it costs money.")
    p.add_argument("--stop-on-fail", action="store_true",
                   help="In isolated mode, skip a feature's higher stages once it fails")
    p.add_argument("--out", default="loadtests/results")
    p.add_argument("--allow-remote", action="store_true", help="Allow a non-localhost target")
    return p.parse_args()


async def main() -> int:
    args = parse_args()
    host = urlparse(args.base_url).hostname or ""
    if host not in ("127.0.0.1", "localhost", "::1") and not args.allow_remote:
        print(f"Refusing to stress {host}: pass --allow-remote if this is a staging server you own.")
        return 2

    stages = [int(s) for s in args.stages.split(",") if s.strip()]
    features = list(FEATURES) if args.features == "all" else [f.strip() for f in args.features.split(",")]
    unknown = [f for f in features if f not in FEATURES]
    if unknown:
        print(f"Unknown feature(s): {unknown}. Choices: {list(FEATURES)}")
        return 2
    if not args.receipts and "receipts" in features:
        features.remove("receipts")
        if args.features != "all":
            print("Note: 'receipts' needs --receipts; skipping it.")

    limits = httpx.Limits(max_connections=max(stages) * 2 + 20, max_keepalive_connections=max(stages) * 2 + 20)
    async with httpx.AsyncClient(base_url=args.base_url, timeout=args.timeout, limits=limits) as client:
        try:
            health = await client.get("/api/health")
            health.raise_for_status()
        except Exception as exc:
            print(f"API not reachable at {args.base_url}/api/health: {exc}")
            return 2

        if args.seeded_users:
            n_users = args.seeded_users
            users, setup_summary = await setup_seeded_users(client, n_users, args.setup_parallel)
        else:
            n_users = args.users or min(max(stages), 200)
            users, setup_summary = await setup_users(client, n_users, args.seed_tx, args.setup_parallel)
        print(f"  ready: {len(users)}/{n_users} users in {setup_summary['seconds']}s, "
              f"setup errors: {setup_summary['errors']}", flush=True)
        if not users:
            print("No users could be created; stopping. Setup errors:",
                  {k: v["error_types"] for k, v in setup_summary["endpoints"].items() if v["errors"]})
            return 1

        think = (args.think_min, max(args.think_min, args.think_max))
        results: list[dict] = []

        if args.mode == "isolated":
            for feat in features:
                print(f"\n== {FEATURES[feat]}", flush=True)
                tasks = FEATURE_TASKS[feat]
                for conc in stages:
                    s = await run_stage(client, users, conc, args.stage_seconds, lambda t=tasks: pick(t), think)
                    v = stage_verdict(s, args.max_error_rate, args.max_p95_ms)
                    print_stage(feat, conc, s, v)
                    results.append({"feature": feat, "users": conc, "verdict": v, "summary": s})
                    if args.stop_on_fail and v != "PASS":
                        break
                    await asyncio.sleep(2)  # let the server drain between stages
        else:
            weights = {f: MIXED_WEIGHTS[f] for f in features}
            feats, w = list(weights), list(weights.values())
            print(f"\n== Mixed load across: {', '.join(feats)}", flush=True)
            for conc in stages:
                s = await run_stage(client, users, conc, args.stage_seconds,
                                    lambda: pick(FEATURE_TASKS[random.choices(feats, weights=w)[0]]), think)
                v = stage_verdict(s, args.max_error_rate, args.max_p95_ms)
                print_stage("mixed", conc, s, v)
                results.append({"feature": "mixed", "users": conc, "verdict": v, "summary": s})
                await asyncio.sleep(2)

    out_dir = Path(args.out) / datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "started": datetime.now().isoformat(timespec="seconds"), "base_url": args.base_url, "mode": args.mode,
        "stages": stages, "stage_seconds": args.stage_seconds, "users_ready": len(users), "seed_tx": args.seed_tx,
        "max_error_rate": args.max_error_rate, "max_p95_ms": args.max_p95_ms,
    }
    (out_dir / "results.json").write_text(
        json.dumps({"meta": meta, "setup": setup_summary, "stages": results}, indent=2), encoding="utf-8")
    write_markdown(out_dir / "results.md", meta, results)
    print(f"\nResults written to {out_dir.resolve()}")
    print("Remove the test accounts with: python loadtests/cleanup.py")
    return 0 if all(r["verdict"] == "PASS" for r in results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
