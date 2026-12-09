"""Bulk-load realistic dummy data into a STRESS database, for load testing.

Creates users with about a year of transactions, monthly budgets, savings goals and a few
custom categories, using PostgreSQL COPY so hundreds of thousands of rows load in seconds.

Every user's e-mail is stress-seed-<n>@loadtest.example.com and the password is the one in
stress.py (PASSWORD), so `stress.py --seeded-users N` can log in as them.

Run from backend/ (the database name must contain "stress"):
  python loadtests/seed_data.py --database-url postgresql://postgres:...@localhost:5432/spendwise_stress
  python loadtests/seed_data.py --database-url ... --users 500 --tx-per-month 200 --months 24

Remove the data with loadtests/cleanup.py (pointed at the same database), or drop the database.
"""

from __future__ import annotations

import argparse
import random
import sys
import time
import uuid
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from app.core.config import normalize_database_url  # noqa: E402
from stress import EMAIL_DOMAIN, PASSWORD  # noqa: E402

# (description, category name, min amount, max amount, payment methods)
EXPENSES = [
    ("Swiggy order", "Food & Dining", 150, 900, ["upi", "credit_card"]),
    ("Zomato dinner", "Food & Dining", 200, 1500, ["upi", "credit_card"]),
    ("Grocery run BigBasket", "Food & Dining", 400, 4000, ["upi", "debit_card"]),
    ("Coffee at Blue Tokai", "Food & Dining", 120, 450, ["upi", "cash"]),
    ("Uber to office", "Transportation", 120, 600, ["upi", "wallet"]),
    ("Fuel HP petrol pump", "Transportation", 500, 3500, ["credit_card", "upi"]),
    ("Metro card recharge", "Transportation", 200, 1000, ["upi"]),
    ("Amazon order", "Shopping", 300, 8000, ["credit_card", "debit_card"]),
    ("Myntra clothes", "Shopping", 800, 5000, ["credit_card"]),
    ("Electricity bill", "Utilities", 900, 3500, ["net_banking", "upi"]),
    ("Mobile recharge", "Utilities", 239, 999, ["upi"]),
    ("Broadband bill", "Utilities", 599, 1499, ["net_banking"]),
    ("Movie tickets", "Entertainment", 300, 1400, ["upi", "credit_card"]),
    ("Pharmacy", "Healthcare", 100, 2500, ["upi", "cash"]),
    ("Doctor consultation", "Healthcare", 500, 1500, ["upi", "cash"]),
    ("Online course", "Education", 500, 6000, ["credit_card"]),
    ("Netflix subscription", "Subscriptions", 199, 649, ["credit_card"]),
    ("Spotify premium", "Subscriptions", 119, 179, ["credit_card"]),
    ("Haircut", "Personal Care", 200, 800, ["cash", "upi"]),
    ("Weekend trip hotel", "Travel", 2500, 12000, ["credit_card"]),
    ("Misc expense", "Other Expense", 50, 1500, ["cash"]),
]
MONTHLY_FIXED = [("Monthly rent", "Housing", 12000, 28000, "bank_transfer")]
INCOMES = [
    ("Freelance payment", "Freelance", 5000, 40000),
    ("Dividend credit", "Investment Income", 500, 6000),
    ("Refund from Amazon", "Refund", 200, 3000),
]
GOALS = ["Emergency fund", "New laptop", "Goa trip", "Car down payment", "Wedding", "Home down payment"]
COLORS = ["#10b981", "#3b82f6", "#f97316", "#8b5cf6", "#ec4899", "#14b8a6"]
BUDGET_CATS = ["Food & Dining", "Transportation", "Shopping", "Utilities", "Entertainment", "Subscriptions",
               "Healthcare", "Housing"]


def month_start(d: date, back: int) -> date:
    y, m = d.year, d.month - back
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, 1)


def days_in(m: date) -> int:
    nxt = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    return (nxt - m).days


def money(lo: float, hi: float) -> Decimal:
    return Decimal(f"{random.uniform(lo, hi):.2f}")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--database-url", required=True)
    p.add_argument("--users", type=int, default=200)
    p.add_argument("--months", type=int, default=12, help="Months of history, including the current one")
    p.add_argument("--tx-per-month", type=int, default=120, help="Average transactions per user per month")
    p.add_argument("--goals", type=int, default=4, help="Savings goals per user")
    p.add_argument("--start-index", type=int, default=0, help="First user number (to add more users later)")
    p.add_argument("--seed", type=int, default=42, help="Random seed, for repeatable data")
    args = p.parse_args()

    url = normalize_database_url(args.database_url).replace("postgresql+psycopg://", "postgresql://")
    dbname = urlparse(url).path.lstrip("/")
    if "stress" not in dbname.lower():
        print(f"Refusing: database '{dbname}' does not contain 'stress'. Use a separate stress-test database.")
        return 2

    random.seed(args.seed)
    from pwdlib import PasswordHash

    pw_hash = PasswordHash.recommended().hash(PASSWORD)  # one hash shared by all seeded users
    today = date.today()
    months = [month_start(today, back) for back in range(args.months - 1, -1, -1)]

    t0 = time.perf_counter()
    with psycopg.connect(url) as conn:
        cats = {(n, t): cid for cid, n, t in conn.execute(
            "SELECT id, name, transaction_type FROM categories WHERE is_system")}
        if len(cats) < 19:
            print(f"Only {len(cats)} system categories found. Run 'alembic upgrade head' on this database first.")
            return 1
        existing = conn.execute("SELECT count(*) FROM users WHERE email LIKE 'stress-seed-%%@' || %s",
                                (EMAIL_DOMAIN,)).fetchone()[0]
        if existing and args.start_index == 0:
            print(f"{existing} seeded users already exist. Use --start-index {existing} to add more, "
                  "or run cleanup.py first.")
            return 1

        counts = {"users": 0, "categories": 0, "transactions": 0, "budgets": 0, "savings_goals": 0}
        with conn.cursor() as cur:
            users, ucats, txs, budgets, goals = [], [], [], [], []
            for i in range(args.start_index, args.start_index + args.users):
                uid = uuid.uuid4()
                users.append((uid, f"Stress Seed {i}", f"stress-seed-{i}@{EMAIL_DOMAIN}", pw_hash, "INR", True))
                salary = Decimal(random.randrange(40000, 200000, 1000))
                own_cat = uuid.uuid4()
                ucats.append((own_cat, uid, "Pet care", "expense", "#f59e0b", "tag", False))
                ucats.append((uuid.uuid4(), uid, "Side gigs", "income", "#22c55e", "tag", False))

                for m in months:
                    dim = days_in(m)
                    last_day = today.day if (m.year, m.month) == (today.year, today.month) else dim
                    share = last_day / dim  # current month is only partly done
                    txs.append((uuid.uuid4(), uid, cats[("Salary", "income")], "Salary credit", salary, "income",
                                m, "bank_transfer", None))
                    for desc, cat, lo, hi, pm in MONTHLY_FIXED:
                        txs.append((uuid.uuid4(), uid, cats[(cat, "expense")], desc, money(lo, hi), "expense",
                                    m, pm, None))
                    n = max(1, int(random.gauss(args.tx_per_month, args.tx_per_month * 0.15) * share))
                    for _ in range(n):
                        d = m + timedelta(days=random.randrange(last_day))
                        if random.random() < 0.05:
                            desc, cat, lo, hi = random.choice(INCOMES)
                            txs.append((uuid.uuid4(), uid, cats[(cat, "income")], desc, money(lo, hi), "income",
                                        d, "bank_transfer", None))
                        elif random.random() < 0.03:
                            txs.append((uuid.uuid4(), uid, own_cat, "Pet food", money(300, 2500), "expense",
                                        d, "upi", None))
                        else:
                            desc, cat, lo, hi, pms = random.choice(EXPENSES)
                            txs.append((uuid.uuid4(), uid, cats[(cat, "expense")], desc, money(lo, hi), "expense",
                                        d, random.choice(pms), random.choice([None, None, None, "weekly", "shared"])))
                    for cat in random.sample(BUDGET_CATS, k=random.randint(5, len(BUDGET_CATS))):
                        amount = Decimal(random.randrange(2000, 30000, 500)) if cat != "Housing" else Decimal(30000)
                        budgets.append((uuid.uuid4(), uid, cats[(cat, "expense")], m, amount,
                                        random.choice([70, 80, 90])))

                for g in range(args.goals):
                    target = Decimal(random.randrange(20000, 1500000, 5000))
                    goals.append((uuid.uuid4(), uid, GOALS[g % len(GOALS)], target,
                                  (target * Decimal(random.uniform(0, 0.9))).quantize(Decimal("0.01")),
                                  today + timedelta(days=random.randint(-30, 900)) if random.random() < 0.8 else None,
                                  COLORS[g % len(COLORS)], "piggy-bank", None))

            copies = [
                ("users", "id, name, email, password_hash, preferred_currency, is_active", users),
                ("categories", "id, user_id, name, transaction_type, color, icon_name, is_system", ucats),
                ("transactions", "id, user_id, category_id, description, amount, transaction_type, "
                                 "transaction_date, payment_method, notes", txs),
                ("budgets", "id, user_id, category_id, month, amount, alert_threshold", budgets),
                ("savings_goals", "id, user_id, name, target_amount, current_amount, target_date, color, "
                                  "icon_name, notes", goals),
            ]
            for table, cols, rows in copies:
                with cur.copy(f"COPY {table} ({cols}) FROM STDIN") as cp:
                    for row in rows:
                        cp.write_row(row)
                counts[table] = len(rows)
                print(f"  {table:<14} {len(rows):>9,} rows", flush=True)
        conn.commit()
        conn.execute("ANALYZE")  # fresh planner statistics, like a database that has been in use

    print(f"Loaded in {time.perf_counter() - t0:.1f}s. Users log in as stress-seed-<n>@{EMAIL_DOMAIN} "
          f"(n = {args.start_index}..{args.start_index + args.users - 1}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
