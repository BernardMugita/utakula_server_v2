"""Cooking instructions, written by the small fast model.

This is what the retired ``/genai/preparation_instructions`` endpoint used to
do. It survives as a tool rather than a route because the question it answers —
"how do I cook this?" — is one a person asks in the middle of a conversation,
not on a screen of its own.

No tools, no history, no user data beyond the food names. That keeps it a single
cheap call and means a recipe can never leak one user's pantry into another's
answer.
"""

from controllers.helpers import ai_usage
from utils.groq_client import PREP_MAX_TOKENS, PREP_MODEL, get_client

_SYSTEM = (
    "You write cooking instructions for a Kenyan home cook.\n\n"
    "Answer in markdown, and only with the recipe — no preamble, no closing "
    "remark. Use a short ## heading per dish, an ingredients list, then "
    "numbered steps. Give quantities for one to two servings unless told "
    "otherwise. Prefer the names, staples and methods a Kenyan kitchen actually "
    "uses; do not substitute an imported ingredient for one that is normal here. "
    "Keep the whole answer under 400 words per dish — this is read on a phone, "
    "standing up, next to a hot pan."
)


async def write_preparation_instructions(foods: list[str]) -> str:
    """Return markdown instructions for cooking ``foods`` together as one meal."""
    client = get_client()

    response = await client.chat.completions.create(
        model=PREP_MODEL,
        max_tokens=PREP_MAX_TOKENS,
        messages=[
            {"role": "system", "content": _SYSTEM},
            {
                "role": "user",
                "content": (
                    "Write preparation instructions for this meal: "
                    + ", ".join(foods)
                ),
            },
        ],
    )
    ai_usage.count(response, recipe=True)

    return (response.choices[0].message.content or "").strip()
