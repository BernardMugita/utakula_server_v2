"""Tracking what is left of a user's home stock while a plan is built.

Pantry mode is not a second generator. It is the same slot-filling pipeline over
a restricted candidate pool, plus this: every allocation decrements a running
balance, and a food drops out of contention once what remains cannot cover a
sensible portion.

The consequence is that a week may not be fully coverable, and that is a result
rather than a failure — see `Shortfall`. Forcing seven days out of a thin pantry
would produce a plan the user cannot actually cook.

## Stock is not only what is already cooked

The question this used to answer was "do you have any githeri". That was the
right question while a pantry could only hold finished dishes. Once it can hold
maize and beans, it is the wrong one: a kitchen with maize and beans in it can
put githeri on the table, and answering "no githeri" to someone holding both is
how a full pantry reads as an empty one.

So the question is now "can you put this on the table", and it is answered by
looking at the dish, then at what the dish is made of, and so on down. A food
can be supplied from stock of itself, from stock of its ingredients, or from
both at once — and what is already cooked is always spent first, because it is
both the least work and the soonest to spoil.

`Recipes` carries the composition graph. Without one this behaves exactly as it
did, which is what keeps a pantry of finished dishes working unchanged.
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Tuple

# Below this there is no point offering a food: it is a garnish, not a portion.
MIN_USABLE_GRAMS = 30.0

# The server refuses to write a cycle, so this is never reached in practice. It
# is here because a graph that went wrong upstream should cost one odd answer,
# not a request that never returns.
MAX_SUPPLY_DEPTH = 6

# How many times to settle for less before giving up on making something. Only
# reached by a graph where two parts of a dish meet again below it, which the
# catalogue does not currently contain.
MAX_SUPPLY_RETRIES = 6

# Below this, stop halving. A tenth of a gram is not a helping of anything.
MIN_MAKEABLE_GRAMS = 0.1


@dataclass(frozen=True)
class Recipes:
    """What each food is made of, in the form the ledger asks about it.

    Quantities are stored per gram of the parent rather than per reference
    portion. The reference division happens once, here, instead of inside every
    supply calculation — which is also the one place it can be got wrong.
    """

    # food id -> ((ingredient id, grams per gram of parent, optional), ...)
    parts: Dict[str, Tuple[Tuple[str, float, bool], ...]] = field(
        default_factory=dict
    )

    @classmethod
    def from_foods(cls, foods: Iterable) -> "Recipes":
        """Read the graph off a list of FoodRead."""
        parts: Dict[str, Tuple[Tuple[str, float, bool], ...]] = {}

        for food in foods:
            edges = getattr(food, "ingredients", None) or []
            if not edges:
                continue

            reference = getattr(food, "reference_portion_grams", None) or 100
            parts[str(food.food_id)] = tuple(
                (
                    str(edge.ingredient_id),
                    edge.grams_per_reference / float(reference),
                    bool(edge.optional),
                )
                for edge in edges
            )

        return cls(parts=parts)

    def of(self, food_id) -> Tuple[Tuple[str, float, bool], ...]:
        return self.parts.get(str(food_id), ())

    def __bool__(self) -> bool:
        return bool(self.parts)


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

    # The composition graph. Empty means "a pantry holds only finished dishes",
    # which is what this was before ingredients existed and is still the right
    # answer for a caller that has not loaded the catalogue.
    recipes: Recipes = field(default_factory=Recipes)

    # How each serving was actually assembled, newest last. One entry per
    # helping: the grams of the served food it accounts for, and the stock that
    # went into it. Resizing a portion downward has to give back what it cost,
    # and only this knows whether that was the cooked dish or four of its
    # ingredients.
    _drawn: Dict[str, List[Tuple[float, List[Tuple[str, float]]]]] = field(
        default_factory=dict, repr=False
    )

    @classmethod
    def from_items(cls, items, recipes: Optional[Recipes] = None) -> "PantryLedger":
        """Build from PantryItemModel rows (or anything with the same fields)."""
        ledger = cls(recipes=recipes or Recipes())
        for item in items:
            key = str(item.food_id)
            # The unique constraint makes one row per food per user, but summing
            # keeps this correct if that ever changes.
            ledger.remaining[key] = ledger.remaining.get(key, 0.0) + float(item.quantity_grams or 0)
            ledger.expires[key] = getattr(item, "expires_at", None)
        return ledger

    # ── what is there ────────────────────────────────────────────────────────

    def available(self, food_id) -> float:
        """Stock of this exact food. What is already cooked, and nothing else."""
        return self.remaining.get(str(food_id), 0.0)

    def producible(self, food_id, _path: frozenset = frozenset(), _depth: int = 0) -> float:
        """The most of this food the ingredients could make, ignoring stock of
        the food itself.

        Bounded by whichever required ingredient runs out first: a kitchen with
        two kilos of flour and one egg can make what one egg allows. Optional
        ingredients never bound it — you can make mandazi without cardamom, and
        a pantry that refused to on those grounds would be useless.

        An upper bound rather than an exact figure. Two dishes made from the
        same flour are each told the whole bag is theirs, which is correct for
        either one alone and optimistic for both — `take` is what settles it,
        by actually spending the flour and reporting what it managed.
        """
        key = str(food_id)
        parts = self.recipes.of(key)

        if not parts or _depth >= MAX_SUPPLY_DEPTH or key in _path:
            return 0.0

        required = [(i, per_gram) for i, per_gram, optional in parts if not optional]
        if not required:
            # Nothing but cupboard items. Food cannot be conjured out of salt.
            return 0.0

        path = _path | {key}
        limit = None

        for ingredient, per_gram in required:
            if per_gram <= 0:
                continue
            supply = self.available(ingredient) + self.producible(
                ingredient, path, _depth + 1
            )
            allows = supply / per_gram
            limit = allows if limit is None else min(limit, allows)

        return round(limit, 1) if limit is not None else 0.0

    def supply(self, food_id) -> float:
        """Everything that could be put on a plate: cooked and cookable."""
        return round(self.available(food_id) + self.producible(food_id), 1)

    def can_supply(self, food_id, grams: float = MIN_USABLE_GRAMS) -> bool:
        return self.supply(food_id) >= max(grams, MIN_USABLE_GRAMS)

    def cap(self, food_id, grams: float) -> float:
        """The largest portion stock allows, never more than asked for."""
        return round(min(grams, self.supply(food_id)), 1)

    # ── spending it ──────────────────────────────────────────────────────────

    def take(self, food_id, grams: float) -> float:
        """Serve a portion, and return how much was actually served.

        What is already cooked goes first — it is the least work and the first
        to spoil — and the remainder is made from ingredients. The caller must
        use the returned figure rather than what it asked for: capacity is
        computed per food, so two dishes drawing on one bag of flour can each
        be promised more than the pair of them can have.
        """
        served, helpings = self._draw(str(food_id), grams, frozenset(), 0)
        if served <= 0:
            return 0.0

        self._drawn.setdefault(str(food_id), []).extend(helpings)
        return round(served, 1)

    def _draw(self, key: str, grams: float, path: frozenset, depth: int):
        """Spend stock to produce `grams` of `key`.

        Returns `(served, helpings)`, where each helping is the grams of `key`
        it accounts for paired with the stock that went into it. Every gram of
        stock in the country leaves through one line — the `remaining` decrement
        below — so those pairs are a complete and exact record of what was
        spent, which is what makes giving it back later exact too.
        """
        if grams <= 0:
            return 0.0, []

        helpings: List[Tuple[float, List[Tuple[str, float]]]] = []

        # Already cooked, so it costs nothing to make and spoils soonest.
        direct = min(grams, self.remaining.get(key, 0.0))
        if direct > 0:
            self._spend(key, direct)
            helpings.append((direct, [(key, direct)]))

        outstanding = grams - direct
        parts = self.recipes.of(key)
        if outstanding <= 0 or not parts or depth >= MAX_SUPPLY_DEPTH or key in path:
            return direct, helpings

        required = [(i, per) for i, per, optional in parts if not optional and per > 0]
        if not required:
            # Nothing but cupboard items. Food cannot be conjured out of salt.
            return direct, helpings

        # Settled against what is on the shelf right now rather than against the
        # capacity quoted earlier, which was per-food and did not know about
        # anything else drawing on the same bag.
        inner = path | {key}
        makeable = outstanding
        for ingredient, per_gram in required:
            supply = self.available(ingredient) + self.producible(
                ingredient, inner, depth + 1
            )
            makeable = min(makeable, supply / per_gram)

        if makeable <= 0:
            return direct, helpings

        # The figure above is worked out per ingredient, so it is optimistic
        # when two of them draw on the same thing further down: a stew of sauce
        # and paste, both made from the one box of tomatoes, is quoted twice the
        # tomatoes it has. So this tries, and on falling short puts everything
        # back and tries for less. Half a portion beats none, and abandoning the
        # attempt with the tomatoes already spent would be worse than either.
        #
        # The catalogue as it stands never needs a second go — no dish has two
        # parts that meet again below it — so this is insurance rather than a
        # working part.
        attempt, made, spent = makeable, 0.0, []

        for _ in range(MAX_SUPPLY_RETRIES):
            made, spent = self._attempt(attempt, parts, inner, depth)
            if made >= attempt - 1e-6:
                break

            self._give_back(spent, 1.0)
            spent = []
            # What it managed is the better guess; nothing at all means the
            # shortage is further down than this can see, so halve and retry.
            attempt = made if made > 0 else attempt / 2
            made = 0.0

            if attempt < MIN_MAKEABLE_GRAMS:
                break

        if made <= 0 or not spent:
            self._give_back(spent, 1.0)
            return direct, helpings

        if made < attempt:
            # Give back what the shrunken helping did not need. Exact, because
            # `spent` is every decrement the attempt made.
            spent = self._give_back(spent, 1 - made / attempt)

        helpings.append((made, spent))
        return round(direct + made, 1), helpings

    def _attempt(self, grams: float, parts, path: frozenset, depth: int):
        """Try to make `grams` of a dish. Returns (achieved, stock spent).

        An optional ingredient coming up short is a dish made without it. A
        required one coming up short is the ceiling.
        """
        spent: List[Tuple[str, float]] = []
        achieved = grams

        for ingredient, per_gram, optional in parts:
            if per_gram <= 0:
                continue

            got, inner_helpings = self._draw(
                ingredient, grams * per_gram, path, depth + 1
            )
            for _, sources in inner_helpings:
                spent.extend(sources)

            if not optional:
                achieved = min(achieved, got / per_gram)

        return achieved, spent

    def _spend(self, key: str, grams: float) -> None:
        self.remaining[key] = round(self.remaining.get(key, 0.0) - grams, 1)
        self.taken[key] = round(self.taken.get(key, 0.0) + grams, 1)

    def _credit(self, key: str, grams: float) -> None:
        self.remaining[key] = round(self.remaining.get(key, 0.0) + grams, 1)
        self.taken[key] = round(max(0.0, self.taken.get(key, 0.0) - grams), 1)

    def _give_back(self, spent: List[Tuple[str, float]], share: float):
        """Return a fraction of everything spent, and report what is still out."""
        kept = []
        for source, grams in spent:
            back = grams * share
            if back > 0:
                self._credit(source, back)
            if grams - back > 0:
                kept.append((source, grams - back))
        return kept

    def restore(self, food_id, grams: float) -> None:
        """Give back stock when a portion is resized downward.

        Unwound newest first, because that is the order it was spent in and the
        only order that cannot return an ingredient a later serving is still
        using. With nothing recorded — a caller seeding stock, or a ledger from
        before this — it credits the food itself, which is what it always did.
        """
        key = str(food_id)
        log = self._drawn.get(key)

        if not log:
            self._credit(key, grams)
            return

        owed = grams
        while owed > 1e-9 and log:
            covered, sources = log[-1]

            if covered <= owed + 1e-9:
                log.pop()
                self._give_back(sources, 1.0)
                owed -= covered
            else:
                # Part of this helping is still on the plate, so only part of
                # what it cost comes back.
                share = owed / covered
                log[-1] = (covered - owed, self._give_back(sources, share))
                owed = 0

        if not log:
            self._drawn.pop(key, None)

    def usable_foods(self, foods: List) -> List:
        """Filter a candidate list to what stock can still put on a plate."""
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
