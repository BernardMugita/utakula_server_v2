"""One place that knows which models we run and how to reach them.

The version of this that came before hardcoded a model id inline in each method
that used it. When one of those ids was retired the calls failed with a
provider error that read like a network fault, and nothing pointed at the two
string literals that had gone stale. Model ids belong in configuration for the
same reason database URLs do: they change on someone else's schedule.

Two models, deliberately:

* ``CHAT_MODEL`` orchestrates. It reads the user's intent and decides which tool
  to call, which is the judgement the whole feature rests on.
* ``PREP_MODEL`` writes cooking instructions. That is bulk prose against a
  checkable shape — the work Haiku is priced for — and running it separately
  keeps a long recipe out of the orchestrating model's context.
"""

import os

from anthropic import AsyncAnthropic

# Sonnet reads intent and picks tools; Haiku writes the prose.
CHAT_MODEL = os.getenv("CHAT_MODEL", "claude-sonnet-5")
PREP_MODEL = os.getenv("PREP_MODEL", "claude-haiku-4-5")

# Chat replies are short by design — a paragraph and maybe a list. Recipes need
# more room, and are the only thing here that reliably runs long.
CHAT_MAX_TOKENS = 4096
PREP_MAX_TOKENS = 4096

# How many times the model may call tools before we stop it. A pantry question
# needs two or three; anything past this is a loop, not a conversation.
MAX_TOOL_ROUNDS = 6

_client: AsyncAnthropic | None = None


def get_client() -> AsyncAnthropic:
    """The shared async client, built on first use.

    Constructed lazily so importing this module does not require the key —
    the test suite imports the tool definitions without ever making a call.
    """
    global _client

    if _client is None:
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError(
                "ANTHROPIC_API_KEY is not set. The assistant cannot answer without it."
            )
        _client = AsyncAnthropic(api_key=api_key)

    return _client
