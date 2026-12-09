"""Delete every account the stress test created (e-mail ending in @loadtest.example.com).

Uses DATABASE_URL from backend/.env, the same database the API under test uses.
Run from backend/:  python loadtests/cleanup.py          (asks first)
                    python loadtests/cleanup.py --yes    (no prompt)
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from sqlalchemy import delete, func, select  # noqa: E402

import app.models  # noqa: E402,F401
from app.db.session import SessionLocal  # noqa: E402
from app.models import Transaction, User  # noqa: E402

PATTERN = "%@loadtest.example.com"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--yes", action="store_true")
    args = parser.parse_args()

    with SessionLocal() as db:
        user_ids = select(User.id).where(User.email.like(PATTERN))
        n_users = db.scalar(select(func.count()).select_from(user_ids.subquery())) or 0
        n_tx = db.scalar(select(func.count(Transaction.id)).where(Transaction.user_id.in_(user_ids))) or 0
        if n_users == 0:
            print("No stress-test accounts found.")
            return 0
        print(f"Found {n_users} stress-test accounts with {n_tx} transactions.")
        if not args.yes and input("Delete them? [y/N] ").strip().lower() != "y":
            print("Nothing deleted.")
            return 0
        # Transactions first: they point at the users' own categories with ON DELETE RESTRICT.
        db.execute(delete(Transaction).where(Transaction.user_id.in_(user_ids)))
        db.execute(delete(User).where(User.email.like(PATTERN)))  # budgets, goals, categories cascade
        db.commit()
        print(f"Deleted {n_users} accounts.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
