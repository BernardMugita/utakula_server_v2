"""One place that knows which models we run and how to reach them.

Model ids live here rather than inline for the reason the retired Gemini
controller demonstrated: it hardcoded two ids in two methods, one of them was
retired upstream, and the failure surfaced as a provider error that read like a
network fault with nothing pointing at the two stale string literals.

Two models, same split as before:

* ``CHAT_MODEL`` orchestrates — reads intent and picks tools. This is the
  judgement the whole feature rests on, so it gets the larger model.
* ``PREP_MODEL`` writes cooking instructions. Bulk prose against a checkable
  shape, and the fastest thing Groq serves.

Both are overridable by environment, because Groq's catalogue moves: models
graduate from preview, and published models have been moved behind Enterprise
pricing with no code change on our side.
"""

import os

from groq import AsyncGroq

# gpt-oss-120b is a production model with strong tool use at 131K context.
# Kimi K2 scores better on tool-calling benchmarks and is the upgrade path if
# the assistant starts picking the wrong tool — at roughly six times the input
# price. Swap via the environment, not here.
CHAT_MODEL = os.getenv("CHAT_MODEL", "openai/gpt-oss-120b")

# The fastest thing Groq serves. A recipe is bulk prose with a shape you can
# check by reading it, which is the cheapest possible thing to get wrong.
PREP_MODEL = os.getenv("PREP_MODEL", "openai/gpt-oss-20b")

# Chat replies are short by design — a paragraph and maybe a list.
CHAT_MAX_TOKENS = 4096
PREP_MAX_TOKENS = 4096

# gpt-oss models accept reasoning_effort; most others reject it outright. Sent
# only when set, so changing CHAT_MODEL to a model without it does not need a
# code change — unset the variable.
CHAT_REASONING_EFFORT = os.getenv("CHAT_REASONING_EFFORT", "low")

# How many times the model may call tools before we stop it. A pantry question
# needs two or three; anything past this is a loop, not a conversation.
MAX_TOOL_ROUNDS = 6

_client: AsyncGroq | None = None


def get_client() -> AsyncGroq:
    """The shared async client, built on first use.

    Constructed lazily so importing this module does not require the key — the
    test suite imports the tool definitions without ever making a call.
    """
    global _client

    if _client is None:
        api_key = os.getenv("GROQ_API_KEY")
        if not api_key:
            raise RuntimeError(
                "GROQ_API_KEY is not set. The assistant cannot answer without it."
            )
        _client = AsyncGroq(api_key=api_key)

    return _client


def chat_tuning() -> dict:
    """Model-specific knobs, omitted when they do not apply.

    Returned as kwargs rather than hardcoded into the request so that swapping
    CHAT_MODEL to something that rejects reasoning_effort is a configuration
    change and not a 400 in production.
    """
    return {"reasoning_effort": CHAT_REASONING_EFFORT} if CHAT_REASONING_EFFORT else {}
