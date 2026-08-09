"""Tracking what is left of a user's home stock while a plan is built.

Pantry mode is not a second generator. It is the same slot-filling pipeline over
a restricted candidate pool, plus this: every allocation decrements a running
balance, and a food drops out of contention once what remains cannot cover a
sensible portion.

The consequence is that a week may not be fully coverable, and that is a result
rather than a failure — see `Shortfall`. Forcing seven days out of a thin pantry
would produce a plan the user cannot actually cook.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

# Below this there is no point offering a food: it is a garnish, not a portion.
MIN_USABLE_GRAMS = 30.0


@dataclass(frozen=True)
class Shortfall:
    """A slot that could not be filled from stock."""

    day: str
    meal: str
    role: str
    needed_grams: float

    def describe(self) -> str:
        return f"{self.day} {self.meal}: no {self.role} left in your stock"


@dataclass
class PantryLedger:
    """Remaining stock per food, decremented as a plan is built."""

    remaining: Dict[str, float] = field(default_factory=dict)
    expires: Dict[str, Optional[datetime]] = field(default_factory=dict)
    taken: Dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_items(cls, items) -> "PantryLedger":
        """Build from PantryItemModel rows (or anything with the same fields)."""
        ledger = cls()
        for item in items:
            key = str(item.food_id)
            # The unique constraint makes one row per food per user, but summing
            # keeps this correct if that ever changes.
            ledger.remaining[key] = ledger.remaining.get(key, 0.0) + float(item.quantity_grams or 0)
            ledger.expires[key] = getattr(item, "expires_at", None)
        return ledger

    def available(self, food_id) -> float:
        return self.remaining.get(str(food_id), 0.0)

    def can_supply(self, food_id, grams: float = MIN_USABLE_GRAMS) -> bool:
        return self.available(food_id) >= max(grams, MIN_USABLE_GRAMS)

    def cap(self, food_id, grams: float) -> float:
        """The largest portion stock allows, never more than asked for."""
        return round(min(grams, self.available(food_id)), 1)

    def take(self, food_id, grams: float) -> float:
        """Remove a portion from stock and return what was actually taken."""
        key = str(food_id)
        actual = min(grams, self.remaining.get(key, 0.0))
        if actual <= 0:
            return 0.0

        self.remaining[key] = round(self.remaining[key] - actual, 1)
        self.taken[key] = round(self.taken.get(key, 0.0) + actual, 1)
        return round(actual, 1)

    def restore(self, food_id, grams: float) -> None:
        """Return stock to the ledger when a portion is resized downward."""
        key = str(food_id)
        self.remaining[key] = round(self.remaining.get(key, 0.0) + grams, 1)
        self.taken[key] = round(max(0.0, self.taken.get(key, 0.0) - grams), 1)

    def usable_foods(self, foods: List) -> List:
        """Filter a candidate list to what stock can still cover."""
        return [food for food in foods if self.can_supply(food.food_id)]

    def days_until_expiry(self, food_id, now: Optional[datetime] = None) -> Optional[float]:
        expires = self.expires.get(str(food_id))
        if expires is None:
            return None
        now = now or datetime.utcnow()
        return (expires - now).total_seconds() / 86400.0


def waste_penalty(ledger: PantryLedger, food_id, now: Optional[datetime] = None) -> float:
    """Lower is better: food near expiry should be used first.

    Returns a value in [0, 1] where 0 means "use this now, it is about to go
    off" and 1 means "no hurry". Food with no expiry date sits in the middle so
    it neither jumps the queue nor is avoided.
    """
    days = ledger.days_until_expiry(food_id, now)
    if days is None:
        return 0.5
    if days <= 0:
        return 0.0
    # Anything more than a week out is not urgent.
    return max(0.0, min(1.0, days / 7.0))
