"""Import every model here so Base.metadata knows about all tables (used by Alembic and tests)."""

from app.models.budget import Budget
from app.models.budget_alert import BudgetAlert
from app.models.category import Category
from app.models.monthly_review import MonthlyReviewSent
from app.models.notification import NotificationSent
from app.models.savings_goal import SavingsGoal
from app.models.tag import Tag, transaction_tags
from app.models.transaction import Transaction
from app.models.user import User

__all__ = [
    "Budget", "BudgetAlert", "Category", "MonthlyReviewSent", "NotificationSent", "SavingsGoal", "Tag",
    "Transaction", "User", "transaction_tags",
]
