# Stress tests

`stress.py` puts load on every SpendWise feature at rising numbers of concurrent users and
reports where each one slows down or starts failing. It only needs `httpx`, which is already
in `requirements.txt`.

| Feature group (`--features`) | What it calls |
|---|---|
| `add_transaction` | create with an Idempotency-Key, and a double-submit check (two identical requests at once must create one row) |
| `transactions` | list, search with filters, get, edit, delete |
| `auth` | login (Argon2), wrong password, `/me`, register |
| `budgets` | list, suggestions, apply suggestions, copy previous month, edit |
| `goals_categories` | goals list, create, contribute; categories list, create |
| `dashboard` | current month and past months |
| `reports` | monthly report and CSV export |
| `smart` | forecast, insights, assistant chat, quick add, categorise, guide questions |
| `receipts` | PDF receipt scan (only with `--receipts`) |

## Run it

Use a separate database, never your real data. Every test account has an e-mail ending in
`@loadtest.example.com`.

```bash
# 1. Start the API against a throwaway database, with the worker count you want to test
DATABASE_URL=postgresql://postgres:...@localhost:5432/spendwise_stress \
  uvicorn app.main:app --port 8000 --workers 2

# 2. In another terminal, from backend/
python loadtests/stress.py                                   # each feature alone, 5/10/25/50 users
python loadtests/stress.py --stages 10,25,50,100,200 --stage-seconds 60 --stop-on-fail
python loadtests/stress.py --mode mixed --stages 25,50,100   # all features at once
python loadtests/stress.py --features dashboard,reports --seed-tx 500   # "as data grows"
python loadtests/stress.py --receipts --features receipts --stages 2,5,10

# 3. Remove the test accounts (uses DATABASE_URL from .env or the environment)
python loadtests/cleanup.py
```

### Realistic data volumes

`seed_data.py` bulk-loads users with a year of history (about 270,000 transactions for 200 users,
in about 15 seconds). It only runs against a database whose name contains "stress". Then
`--seeded-users` logs in as those users instead of registering new ones, and `monitor.py` records
CPU and database connections so you can see what runs out first.

```bash
python loadtests/seed_data.py --database-url postgresql://postgres:...@localhost:5432/spendwise_stress --users 200 --months 12
python loadtests/monitor.py --database-url postgresql://postgres:...@localhost:5432/spendwise_stress --out monitor.csv &
python loadtests/stress.py --seeded-users 200 --stages 10,25,50,100,200 --stage-seconds 30
python loadtests/monitor.py --summary monitor.csv
```

With `AI_PROVIDER=anthropic`, every receipt scan is a paid Claude call. Keep receipt stages small,
or set `AI_PROVIDER=off` to load only SpendWise's own PDF reader.

## Reading the results

Each run writes `loadtests/results/<time>/results.md` and `results.json` (git-ignored). A stage
passes when its error rate is at most 1% and its p95 latency is at most 1000 ms. Change these with
`--max-error-rate` and `--max-p95-ms`. The first table shows each feature's breaking point.

Common error types:
- `http_503`: the API is overloaded. Either a request waited longer than
  `REQUEST_QUEUE_TIMEOUT_SECONDS` for a free slot, or the SQLAlchemy pool ran out
  (`DB_POOL_TIMEOUT_SECONDS`). Both send `Retry-After`.
- `http_500`: a real server error. Check the API log.
- `timeout`: the request took longer than `--timeout`.
- `connection:*`: the server refused or dropped the connection.
- `duplicate_created`: the double-submit check created two transactions.

Run the load generator on a different machine from the API, or at least watch its CPU. Otherwise
the client can become the bottleneck at high user counts. Each worker process has its own pool, so
at most `workers x (DB_POOL_SIZE + DB_MAX_OVERFLOW)` database connections are open at once.
