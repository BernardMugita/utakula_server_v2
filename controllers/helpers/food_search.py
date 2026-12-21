"""Finding a food by the name someone would call it.

The catalogue is a couple of hundred rows, so it is matched in memory: that
allows plurals, near-misses and names in brackets ("Maize Flour (Unga)") without
a search index. Blends are left out; they are prescribed on the Athlete screen
and are not something to look up here.
"""

import re
import unicodedata
from difflib import SequenceMatcher

from sqlalchemy.orm import Session, joinedload

from models.food_model import FoodModel

_BLEND_ROLE = "blend"

# How a food was prepared narrows a match but never makes one: "fresh fish"
# must not find a fresh cucumber.
_DESCRIPTORS = {
    "raw", "cooked", "dry", "dried", "fresh", "boiled", "roasted", "grilled", "fried",
    "plain", "with", "and", "of", "the", "a", "some", "wa", "ya", "za", "na",
}

_EXACT, _PREFIX, _CLOSE = 1.0, 0.7, 0.6
_CLOSE_ENOUGH = 0.8
# Weaker matches are dropped when a much better one exists.
_KEEP_WITHIN = 0.75


def _words(text: str | None) -> list[str]:
    plain = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return [_singular(word) for word in re.findall(r"[a-z0-9]+", plain)]


def _singular(word: str) -> str:
    if word.endswith("oes"):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def _word_score(wanted: str, words: list[str]) -> float:
    if wanted in words:
        return _EXACT
    if len(wanted) >= 3 and any(word.startswith(wanted) for word in words):
        return _PREFIX
    if len(wanted) >= 4 and any(
        SequenceMatcher(None, wanted, word).ratio() >= _CLOSE_ENOUGH for word in words
    ):
        return _CLOSE
    return 0.0


def _score(query: list[str], words: list[str]) -> float:
    scores = {word: _word_score(word, words) for word in query}
    naming = [word for word in query if word not in _DESCRIPTORS]
    if not any(scores[word] for word in naming):
        return 0.0
    return sum(scores.values()) / len(scores)


def search_foods(db: Session, queries: list[str], limit: int = 8) -> dict[str, list[dict]]:
    """The best matches for each query, best first; an empty list for none."""
    foods = [
        (food, _words(food.name) + _words(food.swahili_name))
        for food in db.query(FoodModel).options(joinedload(FoodModel.calories)).all()
        if food.role != _BLEND_ROLE
    ]

    found = {}
    for query in queries:
        wanted = _words(query)
        ranked = sorted(
            (
                (score, words[0] not in wanted, food.name, food)
                for food, words in foods
                if words and (score := _score(wanted, words)) > 0
            ),
            key=lambda match: (-match[0], match[1], match[2]),
        )
        best = ranked[0][0] if ranked else 0
        found[query] = [
            _describe(food) for score, _, _, food in ranked if score >= best * _KEEP_WITHIN
        ][:limit]
    return found


def _describe(food: FoodModel) -> dict:
    described = {
        "food_id": food.id,
        "food_name": food.name,
        "is_plannable": food.is_plannable,
    }
    if food.swahili_name:
        described["swahili_name"] = food.swahili_name
    if food.calories:
        described["kcal_per_100g"] = round(
            food.calories.total / (food.reference_portion_grams or 100) * 100, 1
        )
    return described
