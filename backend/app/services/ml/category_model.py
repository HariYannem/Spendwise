"""SW-12 / SW-23: SpendWise's own category model, trained per user.

Training data:
- the starter examples for the default categories (weight 1), and
- the user's own transactions: description + payment method (weight 4),
  so their own choices and corrections dominate.

The model is rebuilt automatically whenever the user's transactions or
categories change (cached by a cheap fingerprint), and training takes milliseconds.
"""

from __future__ import annotations

import uuid
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
from threading import Lock

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.category import Category
from app.models.transaction import Transaction
from app.services.category_service import accessible_categories_filter
from app.services.ml.naive_bayes import NaiveBayes
from app.services.ml.seed_examples import SEED_EXAMPLES
from app.services.ml.text import features, words

USER_WEIGHT = 4.0
SEED_WEIGHT = 1.0
BASE_PRIOR = 25.0  # every category starts equally likely; the user's own history shifts this
MIN_PROBABILITY = 0.25
# When no whole word is recognised, only letter fragments match (e.g. "ter" in "yesterday"
# looks like "Entertainment"). Then suggest only when the model is very sure.
MIN_PROBABILITY_FRAGMENTS_ONLY = 0.95
KEYWORD_PROBABILITY = 0.9  # an exact dish/merchant word that belongs to one category
CACHE_SIZE = 128


@dataclass
class CategoryPrediction:
    category: Category
    probability: float

    @property
    def confidence(self) -> str:
        if self.probability >= 0.75:
            return "high"
        if self.probability >= 0.45:
            return "medium"
        return "low"


@dataclass
class _Trained:
    model: NaiveBayes
    categories: dict[str, Category]
    # Whole words from the user's own transactions -> categories they used them for.
    user_words: dict[str, set[str]]
    # Whole words from starter examples and category names that belong to exactly one category.
    keywords: dict[str, str]
    # Words the starter examples use in several categories ("tickets", "bill"); too generic to decide.
    generic: set[str]


_cache: OrderedDict[tuple, _Trained] = OrderedDict()
_lock = Lock()


def _fingerprint(db: Session, user_id: uuid.UUID, ttype: str) -> tuple:
    tx = db.execute(
        select(func.count(Transaction.id), func.max(Transaction.updated_at)).where(
            Transaction.user_id == user_id, Transaction.transaction_type == ttype
        )
    ).one()
    cats = db.execute(
        select(func.count(Category.id), func.max(Category.created_at)).where(
            accessible_categories_filter(user_id), Category.transaction_type == ttype
        )
    ).one()
    return (user_id, ttype, *tx, *cats)


def _train(db: Session, user_id: uuid.UUID, ttype: str) -> _Trained:
    categories = db.scalars(
        select(Category).where(accessible_categories_filter(user_id), Category.transaction_type == ttype)
    ).all()
    by_id = {str(c.id): c for c in categories}
    samples: list[tuple[list[str], str, float]] = []

    keyword_owners: dict[str, set[str]] = defaultdict(set)
    for c in categories:
        phrases = [*(SEED_EXAMPLES.get(c.name, []) if c.is_system else []), c.name]
        for phrase in phrases:
            # Every category, including custom ones, learns from its own name.
            samples.append((features(phrase), str(c.id), SEED_WEIGHT))
            for w in words(phrase):
                if len(w) >= 3:
                    keyword_owners[w].add(str(c.id))
    keywords = {w: next(iter(owners)) for w, owners in keyword_owners.items() if len(owners) == 1}
    generic = {w for w, owners in keyword_owners.items() if len(owners) > 1}

    rows = db.execute(
        select(Transaction.description, Transaction.payment_method, Transaction.category_id).where(
            Transaction.user_id == user_id, Transaction.transaction_type == ttype
        )
    ).all()
    user_words: dict[str, set[str]] = defaultdict(set)
    for description, method, category_id in rows:
        if str(category_id) in by_id:
            extra = [f"pm:{method}"] if method else None
            samples.append((features(description, extra), str(category_id), USER_WEIGHT))
            for w in words(description):
                user_words[w].add(str(category_id))

    # Priors: equal for every category, plus the user's own transactions. How many starter
    # examples a category has (Food & Dining lists hundreds of dishes) doesn't make it more likely.
    priors = {cid: BASE_PRIOR for cid in by_id}
    for _, _, category_id in rows:
        if str(category_id) in priors:
            priors[str(category_id)] += USER_WEIGHT
    return _Trained(NaiveBayes().fit(samples, priors=priors), by_id, dict(user_words), keywords, generic)


def _model(db: Session, user_id: uuid.UUID, ttype: str) -> _Trained:
    key = _fingerprint(db, user_id, ttype)
    with _lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    trained = _train(db, user_id, ttype)
    with _lock:
        _cache[key] = trained
        while len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    return trained


def predict_category(
    db: Session, user_id: uuid.UUID, description: str, transaction_type: str, payment_method: str | None = None
) -> CategoryPrediction | None:
    """Best category for this description, or None when there's nothing reliable to go on.

    1. Distinctive words the user has used in their own transactions -> the classifier, which
       weighs their choices heavily (so "Decathlon" follows what they filed it under).
    2. Otherwise, whole words that belong to exactly one category in the starter examples
       ("sushi", "jamun", "netflix") decide directly.
    3. Otherwise the classifier, with a higher bar when only letter fragments match.
    """
    trained = _model(db, user_id, transaction_type)
    desc_words = words(description)
    text_features = features(description)
    if not any(f in trained.model.vocab for f in text_features):
        return None  # never guess from the payment method alone
    extra = [f"pm:{payment_method}"] if payment_method else []

    def classify(min_prob: float) -> CategoryPrediction | None:
        ranked = trained.model.predict(text_features + extra)
        if not ranked or ranked[0][1] < min_prob:
            return None
        return CategoryPrediction(trained.categories[ranked[0][0]], ranked[0][1])

    if any(w in trained.user_words and w not in trained.generic for w in desc_words):
        return classify(MIN_PROBABILITY)

    votes = Counter(trained.keywords[w] for w in desc_words if w in trained.keywords)
    if votes:
        (label, n), *rest = votes.most_common()
        if not rest or n > rest[0][1]:
            return CategoryPrediction(trained.categories[label], KEYWORD_PROBABILITY if not rest else 0.7)

    knows_a_word = any(f.startswith("w:") and f in trained.model.vocab for f in text_features)
    return classify(MIN_PROBABILITY if knows_a_word else MIN_PROBABILITY_FRAGMENTS_ONLY)


def clear_cache() -> None:
    with _lock:
        _cache.clear()
