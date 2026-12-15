"""Turning one prescribed serving into a kit that can go in a box.

A kit is a branded, sealed container (500 ml, or 1 litre when the dose needs
it), one measured dose of everything that survives in a sealed pack, and a
printed card. A few ingredients (fresh ginger) ship in a sachet of their own
so they do not taint the rest. Perishables (milk, bananas)
are not shipped. The card tells the customer exactly how much of each to buy,
because the dose is sized for them and a "glass of milk" would undo the sizing.

Pure: takes the serving the prescription engine already built and returns
what the packer packs and what the card says.
"""

from dataclasses import dataclass
from typing import Any, Dict, List, Sequence

# The branded containers, smallest first. A kit gets the smallest the shake
# fits in.
CONTAINERS_ML = (500, 1000)


def container_for(shake_ml: int) -> int:
    for size in CONTAINERS_ML:
        if shake_ml <= size:
            return size
    return CONTAINERS_ML[-1]


def container_name(ml: int) -> str:
    return f"{ml // 1000} litre" if ml % 1000 == 0 else f"{ml} ml"


@dataclass(frozen=True)
class Kit:
    packed: List[Dict[str, Any]]
    buy_fresh: List[Dict[str, Any]]
    instructions: List[str]
    # Roughly what the blended shake comes to. Grams stand in for millilitres:
    # these blends are mostly milk and water, which is close enough for "will
    # it fit in the container".
    shake_ml: int
    container_ml: int


def _amount(item: Dict[str, Any]) -> str:
    return f"{item['grams']:g} g {item['name']}"


def _join(parts: Sequence[str]) -> str:
    if len(parts) <= 1:
        return "".join(parts)
    return ", ".join(parts[:-1]) + " and " + parts[-1]


def pack_kit(
    blend_name: str,
    slot: str,
    ingredients: Sequence[Dict[str, Any]],
    warnings: Sequence[str] = (),
) -> Kit:
    """Split a serving's ingredients into the pack and the shopping, and write the card.

    ``ingredients`` are the serving's own: ``{name, food_id, grams_scaled,
    optional, perishable, sealed_separately}``.
    """
    packed, buy_fresh = [], []
    for item in ingredients:
        entry = {
            "name": item["name"],
            "food_id": item["food_id"],
            "grams": round(float(item["grams_scaled"]), 1),
        }
        if item.get("perishable"):
            buy_fresh.append(entry)
        else:
            packed.append({
                **entry,
                "optional": bool(item.get("optional")),
                "sealed_separately": bool(item.get("sealed_separately")),
            })

    shake_ml = int(round(sum(float(i["grams_scaled"]) for i in ingredients)))
    container_ml = container_for(shake_ml)

    card = [f"{blend_name}: one dose, measured for you."]
    if buy_fresh:
        card.append(
            f"You add, fresh: {_join([_amount(i) for i in buy_fresh])}. "
            "Weigh them if you can; the dose is sized to you."
        )
        card.append("Put the fresh ingredients in a blender, then open the sealed pack and tip it all in.")
    else:
        card.append("Open the sealed pack and tip it all into a blender.")

    separate = [i["name"] for i in packed if i["sealed_separately"]]
    if len(separate) == 1:
        card.append(f"{separate[0]} comes in its own sachet.")
    elif separate:
        card.append(f"{_join(separate)} come in their own sachets.")

    optional = [i["name"] for i in packed if i["optional"]]
    if optional:
        card.append(f"Optional: {_join(optional)}. Add to taste, or leave out.")

    card.append("Blend for 45–60 seconds, until smooth.")
    card.append(f"Pour into your Utakula {container_name(container_ml)} container.")
    if shake_ml > container_ml:
        card.append(
            f"Your dose makes about {shake_ml} ml, more than the container holds. "
            "Drink the rest straight away; it is part of the dose."
        )

    if slot == "pre":
        card.append("Drink it 30–60 minutes before you train.")
    else:
        card.append("Drink it within 30 minutes of finishing your session.")

    card.append("Drink within 2 hours of blending, or keep it in the fridge.")
    card.append("Until then, keep the sealed pack somewhere cool and dry.")
    card.extend(warnings)

    return Kit(
        packed=packed,
        buy_fresh=buy_fresh,
        instructions=card,
        shake_ml=shake_ml,
        container_ml=container_ml,
    )
