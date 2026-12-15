"""Keeping the thing an athlete is allergic to out of their glass.

Every rule here was inert in the first cut: the controller read allergies off
a user record that has never had the column, so the substitution engine was
handed an empty list on every call and a peanut-allergic athlete was served
groundnuts. These tests exercise the engine directly, on the vocabulary the
profile actually stores.
"""

import pytest

from controllers.helpers.blend_substitutions import (
    KIDNEY_PROTEIN_CEILING_G,
    BlendSubstitutions,
    avoidance_set,
)

# Allergens carried by the foods a swap can reach for. Mirrors the library.
CANDIDATES = {
    "Skim Milk Powder": ["dairy"],
    "Skim Milk": ["dairy"],
    "Whole Milk": ["dairy"],
    "Coconut Milk": [],
    "Coconut Water": [],
    "Chia Seeds": [],
    "Groundnuts (Roasted)": ["peanuts"],
    "Sweet Potato (Boiled)": [],
    "Banana": [],
}


def recipe(*names_and_grams):
    return [
        {
            "name": name,
            "food_id": f"id-{name}",
            "grams": grams,
            "optional": False,
            "allergens": CANDIDATES.get(name, []),
        }
        for name, grams in names_and_grams
    ]


NGUVU = recipe(
    ("Rolled Oats", 40.0),
    ("Banana", 100.0),
    ("Groundnuts (Roasted)", 20.0),
    ("Honey", 15.0),
    ("Whole Milk", 250.0),
    ("Skim Milk Powder", 25.0),
)


def names(ingredients):
    return {item["name"] for item in ingredients}


def grams_of(ingredients, name):
    return next(item["grams"] for item in ingredients if item["name"] == name)


# ── translating what a user says into what a blend understands ────────────────

@pytest.mark.parametrize(
    "allergies,restrictions,conditions,expected",
    [
        (["peanuts"], [], [], {"peanuts"}),
        ([], ["nut_free"], [], {"peanuts", "tree_nuts"}),
        ([], ["dairy_free"], [], {"dairy"}),
        ([], ["vegan"], [], {"dairy"}),
        # A condition implies an avoidance the user never spelled out.
        ([], [], ["lactose_intolerance"], {"dairy"}),
        ([], [], ["celiac_disease"], {"gluten"}),
        # Sources combine rather than override each other.
        (["peanuts"], ["dairy_free"], ["celiac_disease"], {"peanuts", "dairy", "gluten"}),
        # A condition with no dietary implication for a blend contributes nothing.
        ([], [], ["gerd"], set()),
        # Nothing stated, nothing avoided.
        ([], [], [], set()),
        (None, None, None, set()),
    ],
)
def test_avoidance_set(allergies, restrictions, conditions, expected):
    assert avoidance_set(allergies, restrictions, conditions) == expected


# ── swaps ─────────────────────────────────────────────────────────────────────

def test_a_nut_allergy_removes_the_groundnuts():
    result, warnings = BlendSubstitutions.apply(NGUVU, {"peanuts"}, CANDIDATES)

    assert "Groundnuts (Roasted)" not in names(result)
    assert any("Groundnuts" in w for w in warnings)


def test_a_dairy_allergy_removes_every_dairy_ingredient():
    result, _ = BlendSubstitutions.apply(NGUVU, {"dairy"}, CANDIDATES)

    remaining = names(result)
    assert "Whole Milk" not in remaining
    assert "Skim Milk Powder" not in remaining
    assert "Coconut Milk" in remaining


def test_a_swap_never_reaches_for_something_else_forbidden():
    """The bug this guards: nut-free swapped groundnuts for milk powder, for
    an athlete who could not have dairy either."""
    result, _ = BlendSubstitutions.apply(NGUVU, {"peanuts", "dairy"}, CANDIDATES)

    for item in result:
        assert not set(CANDIDATES.get(item["name"], [])) & {"peanuts", "dairy"}


def test_coeliac_swaps_oats_even_though_oats_carry_no_gluten_tag():
    # Commodity oats here are milled alongside wheat and are not certified.
    result, _ = BlendSubstitutions.apply(NGUVU, {"gluten"}, CANDIDATES)

    assert "Rolled Oats" not in names(result)
    assert "Sweet Potato (Boiled)" in names(result)


def test_high_blood_pressure_drops_the_added_salt():
    salted = recipe(("Banana", 120.0), ("Salt", 0.5))

    result, warnings = BlendSubstitutions.apply(
        salted, set(), CANDIDATES, conditions=["hypertension"]
    )

    assert "Salt" not in names(result)
    assert any("salt" in w.lower() for w in warnings)


def test_a_swap_folds_into_an_ingredient_the_recipe_already_has():
    """Nguvu already contains milk powder, and the nut swap adds more of it.
    Two lines of the same thing is a shopping error waiting to happen."""
    result, _ = BlendSubstitutions.apply(NGUVU, {"peanuts"}, CANDIDATES)

    powder = [i for i in result if i["name"] == "Skim Milk Powder"]
    assert len(powder) == 1
    # 25 g in the recipe, plus 0.60 x the 20 g of groundnuts removed.
    assert powder[0]["grams"] == pytest.approx(37.0, abs=0.1)


def test_a_swap_scales_with_the_amount_removed():
    light = recipe(("Groundnuts (Roasted)", 10.0))
    heavy = recipe(("Groundnuts (Roasted)", 40.0))

    light_out, _ = BlendSubstitutions.apply(light, {"peanuts"}, CANDIDATES)
    heavy_out, _ = BlendSubstitutions.apply(heavy, {"peanuts"}, CANDIDATES)

    assert grams_of(heavy_out, "Skim Milk Powder") == pytest.approx(
        4 * grams_of(light_out, "Skim Milk Powder"), abs=0.1
    )


def test_an_untouched_recipe_comes_back_unchanged():
    result, warnings = BlendSubstitutions.apply(NGUVU, set(), CANDIDATES)

    assert names(result) == names(NGUVU)
    assert warnings == []


def test_an_ingredient_with_no_safe_replacement_is_dropped_and_reported():
    unswappable = recipe(("Honey", 15.0))
    unswappable[0]["allergens"] = ["pollen"]

    result, warnings = BlendSubstitutions.apply(unswappable, {"pollen"}, CANDIDATES)

    assert result == []
    assert any("Honey" in w for w in warnings)


def test_a_swap_holds_the_calories_roughly_level():
    """Matching protein gram for gram with a fattier food turned a 650 kcal
    recovery drink into a 940 kcal one. Being short on protein and saying so
    is the better failure."""
    swapped, _ = BlendSubstitutions.apply(NGUVU, {"peanuts", "dairy"}, CANDIDATES)

    fats = {"Chia Seeds", "Coconut Milk"}
    added_fat_grams = sum(i["grams"] for i in swapped if i["name"] in fats)

    assert added_fat_grams < 80.0


# ── what a catalogue can say before anything is prescribed ────────────────────

@pytest.mark.parametrize(
    "avoid,needs_swap,adaptable",
    [
        (set(), False, True),
        ({"peanuts"}, True, True),
        ({"dairy"}, True, True),
        ({"peanuts", "dairy"}, True, True),
        # Nothing replaces honey, so a blend containing it cannot be adapted.
        ({"pollen"}, False, True),
    ],
)
def test_adaptability(avoid, needs_swap, adaptable):
    assert BlendSubstitutions.adaptability(NGUVU, avoid, CANDIDATES) == (
        needs_swap,
        adaptable,
    )


def test_a_blend_with_an_unswappable_ingredient_is_not_adaptable():
    blend = recipe(("Honey", 15.0))
    blend[0]["allergens"] = ["pollen"]

    assert BlendSubstitutions.adaptability(blend, {"pollen"}, CANDIDATES) == (True, False)


# ── refusals ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "conditions,protein_g,allowed",
    [
        (["kidney_disease"], KIDNEY_PROTEIN_CEILING_G + 10, False),
        (["kidney_disease"], KIDNEY_PROTEIN_CEILING_G - 5, True),
        # The ceiling is a ceiling, not a wall to bounce off.
        (["kidney_disease"], KIDNEY_PROTEIN_CEILING_G, True),
        # Same protein, no condition: fine.
        ([], KIDNEY_PROTEIN_CEILING_G + 10, True),
        # An unrelated condition does not gate on protein.
        (["diabetes"], KIDNEY_PROTEIN_CEILING_G + 10, True),
        (None, 30.0, True),
    ],
)
def test_medical_suitability_is_judged_on_content_not_on_name(
    conditions, protein_g, allowed
):
    ok, reason = BlendSubstitutions.check_medical_suitability(conditions, protein_g)

    assert ok is allowed
    assert (reason is None) is allowed


def test_a_refusal_explains_itself():
    _, reason = BlendSubstitutions.check_medical_suitability(["kidney_disease"], 30.0)
    assert "30 g" in reason


# ── advisories ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "conditions,sugar_grams,expect_note",
    [
        (["diabetes"], 30.0, True),
        (["diabetes"], 5.0, False),
        ([], 30.0, False),
    ],
)
def test_sugar_advisory_for_diabetes(conditions, sugar_grams, expect_note):
    blend = recipe(("Banana", 100.0), ("Honey", sugar_grams))

    notes = BlendSubstitutions.advisories(conditions, blend)

    assert bool(notes) is expect_note


# ── protein honesty ───────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "slot,protein_g,weight_kg,expect_warning",
    [
        # 70 kg athlete needs 21 g after a session.
        ("post", 15.0, 70.0, True),
        ("post", 25.0, 70.0, False),
        ("post", 21.0, 70.0, False),
        # Pre-session carries no protein target.
        ("pre", 5.0, 70.0, False),
        # A heavier athlete needs more of it.
        ("post", 22.0, 90.0, True),
    ],
)
def test_a_short_serving_says_so(slot, protein_g, weight_kg, expect_warning):
    warning = BlendSubstitutions.protein_shortfall_warning(slot, protein_g, weight_kg)
    assert bool(warning) is expect_warning
