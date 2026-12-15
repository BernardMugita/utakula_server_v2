"""Making a blend safe for the person about to drink it.

Two different jobs live here, and the difference matters. A *substitution*
keeps the drink and changes what goes in it — a nut allergy takes the
groundnuts out and puts something else in. A *refusal* declines to prescribe
at all, because no rearrangement of the ingredients makes it appropriate.

Nothing here invents a nutrition figure. Swaps only ever rewrite the
ingredient list; the caller re-totals from the ingredients that survive, so a
swapped blend reports what it actually contains rather than what the original
recipe contained.
"""

import logging
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

# Restrictions and conditions that imply avoiding an allergen tag. Users state
# these in different vocabularies; blends only understand allergen tags.
IMPLIED_AVOIDANCES: Dict[str, Tuple[str, ...]] = {
    # Dietary restrictions
    "dairy_free": ("dairy",),
    "nut_free": ("peanuts", "tree_nuts"),
    "gluten_free": ("gluten",),
    "vegan": ("dairy",),
    # Medical conditions
    "lactose_intolerance": ("dairy",),
    "celiac_disease": ("gluten",),
}

# Ingredients to treat as carrying a tag even though the food row does not.
# Oats are naturally gluten free, but commodity oats in this market are milled
# alongside wheat and are not certified, so coeliac users get the swap anyway.
TAG_UNSAFE_INGREDIENTS: Dict[str, Tuple[str, ...]] = {
    "gluten": ("Rolled Oats",),
    "wheat": ("Rolled Oats",),
}

# What replaces a removed ingredient, per gram removed. Each entry is an
# ordered list of candidate groups: the first group whose every member is
# itself safe for this athlete wins, so a nut swap that reaches for milk
# powder still has somewhere to go when dairy is also out.
#
# Ratios are set to hold calories roughly level, not to match protein gram for
# gram. Matching protein with a fattier food turns a 650 kcal recovery drink
# into a 940 kcal one, which is a worse outcome than being told the blend is
# short and to eat something. `protein_shortfall_warning` says so when it is.
SWAPS: Dict[str, List[List[Tuple[str, float]]]] = {
    "Groundnuts (Roasted)": [
        [("Skim Milk Powder", 0.60), ("Chia Seeds", 0.50)],
        [("Chia Seeds", 0.80)],
    ],
    "Whole Milk": [
        [("Skim Milk", 1.00), ("Skim Milk Powder", 0.04)],
        # Coconut milk is nearly four times the calories of cow's milk, so it
        # goes in as a splash for body and coconut water carries the volume.
        [("Coconut Milk", 0.15), ("Coconut Water", 0.85)],
    ],
    "Skim Milk": [
        [("Coconut Milk", 0.10), ("Coconut Water", 0.90)],
    ],
    "Skim Milk Powder": [
        [("Groundnuts (Roasted)", 1.40)],
        [("Chia Seeds", 0.60)],
    ],
    "Rolled Oats": [
        [("Sweet Potato (Boiled)", 2.50)],
        [("Banana", 2.00)],
    ],
}

# Post-session protein target, in grams per kg of body weight. A swapped blend
# that lands under this is still served, but the athlete is told so they can
# close the gap with food rather than assume it is covered.
POST_PROTEIN_G_PER_KG = 0.30

# Above this much protein in a single serving, a blend is not appropriate for
# someone managing kidney disease. Their daily protein allowance is set by a
# clinician and one drink can consume most of it.
KIDNEY_PROTEIN_CEILING_G = 20.0

# Free sugars past this point in one glass is worth flagging to someone
# managing blood sugar, even though the blend is otherwise suitable.
DIABETES_SUGAR_SOURCES = ("Honey", "Dried Dates")
DIABETES_SUGAR_SOURCE_CEILING_G = 20.0

# Salt is in a couple of blends to replace what a long session sweats out.
# It comes straight back out for anyone managing blood pressure.
SODIUM_INGREDIENTS = ("Salt",)


def avoidance_set(
    allergies: Optional[Sequence[str]],
    dietary_restrictions: Optional[Sequence[str]],
    medical_conditions: Optional[Sequence[str]],
) -> Set[str]:
    """Every allergen tag this athlete must not be served.

    Allergies are already tags. Restrictions and conditions are translated
    through `IMPLIED_AVOIDANCES`; anything unrecognised is ignored rather than
    guessed at.
    """
    avoid: Set[str] = set()

    for allergy in allergies or []:
        avoid.add(str(allergy).strip().lower())

    for stated in list(dietary_restrictions or []) + list(medical_conditions or []):
        avoid.update(IMPLIED_AVOIDANCES.get(str(stated).strip().lower(), ()))

    return avoid


def _is_unsafe(name: str, allergens: Iterable[str], avoid: Set[str]) -> bool:
    if set(a.lower() for a in allergens or []) & avoid:
        return True
    return any(name in TAG_UNSAFE_INGREDIENTS.get(tag, ()) for tag in avoid)


class BlendSubstitutions:
    """Dietary swaps and medical refusals, applied before a blend is dosed."""

    @classmethod
    def check_medical_suitability(
        cls,
        conditions: Optional[Sequence[str]],
        protein_g: float,
    ) -> Tuple[bool, Optional[str]]:
        """Whether this blend may be prescribed at all.

        Judged on what the blend contains rather than on its name, so a blend
        added later is covered without touching this list.
        """
        stated = {str(c).strip().lower() for c in conditions or []}

        if "kidney_disease" in stated and protein_g > KIDNEY_PROTEIN_CEILING_G:
            return False, (
                f"This blend carries {protein_g:.0f} g of protein in one serving, which is "
                "too much to prescribe without knowing the daily allowance your kidney "
                "care team has set. Ask them what fits, and use the meal plan in the "
                "meantime."
            )

        return True, None

    @classmethod
    def advisories(
        cls,
        conditions: Optional[Sequence[str]],
        ingredients: Sequence[Dict[str, Any]],
    ) -> List[str]:
        """Things worth saying about a blend that is still safe to serve."""
        stated = {str(c).strip().lower() for c in conditions or []}
        notes: List[str] = []

        if "diabetes" in stated:
            sugar_grams = sum(
                item["grams"]
                for item in ingredients
                if item["name"] in DIABETES_SUGAR_SOURCES
            )
            if sugar_grams > DIABETES_SUGAR_SOURCE_CEILING_G:
                notes.append(
                    "This blend leans on fast sugars to refill your muscles quickly. "
                    "That is the point of it around training, but check your levels the "
                    "way you normally would and skip it on rest days."
                )

        return notes

    @classmethod
    def adaptability(
        cls,
        ingredients: Sequence[Dict[str, Any]],
        avoid: Set[str],
        candidate_allergens: Dict[str, List[str]],
    ) -> Tuple[bool, bool]:
        """Whether this blend needs swapping, and whether swapping can work.

        Lets a catalogue show "we can adapt this" instead of hiding it. Every
        blend in the library contains dairy, so hiding on an allergen clash
        empties the whole catalogue for a lactose-intolerant athlete and makes
        a working feature look broken.
        """
        needs_swap = False
        adaptable = True

        for item in ingredients:
            if not _is_unsafe(item["name"], item.get("allergens") or [], avoid):
                continue

            needs_swap = True
            has_route = any(
                all(
                    not _is_unsafe(candidate, candidate_allergens.get(candidate, []), avoid)
                    for candidate, _ in group
                )
                for group in SWAPS.get(item["name"], [])
            )
            if not has_route:
                adaptable = False

        return needs_swap, adaptable

    @classmethod
    def apply(
        cls,
        ingredients: Sequence[Dict[str, Any]],
        avoid: Set[str],
        candidate_allergens: Dict[str, List[str]],
        conditions: Optional[Sequence[str]] = None,
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """Rewrite an ingredient list so nothing in it is off limits.

        `ingredients` are dicts of {name, food_id, grams, optional, allergens}.
        `candidate_allergens` maps every possible replacement name to its
        allergens, so a replacement can be checked before it is chosen.

        Returns the rewritten list and the warnings worth showing. Removed
        ingredients with no safe replacement are dropped and reported, never
        silently kept.
        """
        stated = {str(c).strip().lower() for c in conditions or []}
        kept: List[Dict[str, Any]] = []
        warnings: List[str] = []
        dropped_without_swap: List[str] = []

        def replacement_is_safe(name: str) -> bool:
            return not _is_unsafe(name, candidate_allergens.get(name, []), avoid)

        for item in ingredients:
            name = item["name"]

            if "hypertension" in stated and name in SODIUM_INGREDIENTS:
                warnings.append(
                    "Left the added salt out because of your blood pressure. Drink to "
                    "thirst during the session instead."
                )
                continue

            if not _is_unsafe(name, item.get("allergens") or [], avoid):
                kept.append(dict(item))
                continue

            grams_removed = item["grams"]
            chosen: Optional[List[Tuple[str, float]]] = None

            for group in SWAPS.get(name, []):
                if all(replacement_is_safe(candidate) for candidate, _ in group):
                    chosen = group
                    break

            if chosen is None:
                dropped_without_swap.append(name)
                continue

            for candidate, ratio in chosen:
                kept.append(
                    {
                        "name": candidate,
                        "food_id": None,
                        "grams": round(grams_removed * ratio, 1),
                        "optional": item.get("optional", False),
                        "substituted": True,
                    }
                )

            warnings.append(
                f"Swapped {name} for {' and '.join(c for c, _ in chosen)}."
            )

        if dropped_without_swap:
            warnings.append(
                f"Left out {', '.join(sorted(set(dropped_without_swap)))} — nothing in the "
                "library replaces it within your restrictions. The blend is lighter than "
                "the recipe intends."
            )

        return cls._merge_duplicates(kept), warnings

    @staticmethod
    def _merge_duplicates(ingredients: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Fold repeated ingredients into one line.

        A swap can name something the recipe already contains — taking out
        groundnuts adds milk powder to a blend that has milk powder in it — and
        two lines of the same thing is a shopping error waiting to happen.
        """
        merged: Dict[str, Dict[str, Any]] = {}

        for item in ingredients:
            name = item["name"]
            if name in merged:
                merged[name]["grams"] = round(merged[name]["grams"] + item["grams"], 1)
                # A duplicate is only optional if every contribution was.
                merged[name]["optional"] = merged[name].get("optional", False) and item.get(
                    "optional", False
                )
                merged[name]["substituted"] = merged[name].get(
                    "substituted", False
                ) or item.get("substituted", False)
            else:
                merged[name] = dict(item)

        return list(merged.values())

    @staticmethod
    def protein_shortfall_warning(
        slot: str, protein_g: float, weight_kg: float
    ) -> Optional[str]:
        """Say so when a served blend lands under the post-session target.

        Only meaningful after a swap has taken protein out; the authored
        recipes clear it by design.
        """
        if slot != "post" or weight_kg <= 0:
            return None

        target = POST_PROTEIN_G_PER_KG * weight_kg
        if protein_g >= target:
            return None

        return (
            f"This serving carries {protein_g:.0f} g of protein, under the {target:.0f} g "
            "your body weight calls for after training. Eat a protein-rich meal within "
            "the next couple of hours."
        )
