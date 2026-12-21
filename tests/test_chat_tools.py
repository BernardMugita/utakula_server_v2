"""The assistant's tool surface, checked without a model in the loop.

Everything here is worth failing a build over, and none of it costs an API call.
Strict schemas are the difference between a model that fills in arguments
correctly and one that quietly invents a field name, and the guardrail cases are
the ones where being wrong matters most.
"""

import asyncio
import inspect

import pytest

from controllers.helpers import chat_tools
from controllers.helpers.chat_context import build_tools, system_message
from controllers.helpers.feature_access import Access
from controllers.helpers.chat_tools import (
    TOOL_DEFINITIONS,
    TOOL_DISPATCH,
    ToolContext,
    run_tool,
    tool_names,
)

TOOL_NAMES = tool_names()


def _system_text() -> str:
    return system_message()["content"]


@pytest.fixture
def ctx(monkeypatch):
    # Paid tools look up the caller's tier first. These tests are about the
    # adapters, so every feature is open; test_feature_access covers the gate.
    monkeypatch.setattr(chat_tools, "access_for", lambda db, user_id, feature: Access.FULL)
    return ToolContext(db=None, current_user={"user_id": "u1"}, authorization="Bearer t")


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tool", TOOL_DEFINITIONS, ids=TOOL_NAMES)
def test_wire_shape_is_openai_function(tool):
    """Groq speaks the OpenAI shape, not a flat tool object.

    A flat `{name, description, input_schema}` is not rejected as malformed —
    it is rejected as a missing `function` field, which reads like a bug in our
    own code rather than a provider format mismatch.
    """
    assert tool["type"] == "function"
    assert set(tool) == {"type", "function"}
    assert "parameters" in tool["function"]
    assert "input_schema" not in tool["function"]


@pytest.mark.parametrize("tool", TOOL_DEFINITIONS, ids=TOOL_NAMES)
def test_schema_is_closed(tool):
    """A closed, fully-required schema is what stops invented field names.

    This holds whether or not the provider enforces `strict` — which is the
    point of checking it here rather than trusting the flag.
    """
    schema = tool["function"]["parameters"]

    assert schema["additionalProperties"] is False
    assert set(schema.get("properties", {})) == set(schema.get("required", []))


@pytest.mark.parametrize("tool", TOOL_DEFINITIONS, ids=TOOL_NAMES)
def test_strict_is_off_until_confirmed(tool):
    """Groq does not document `strict` on the function object.

    An undocumented field is as likely to be rejected as ignored, and a 400 on
    every chat request is worse than unenforced schemas. GROQ_STRICT_TOOLS
    turns it on once the model in use is known to accept it.
    """
    if chat_tools.STRICT_TOOLS:
        assert tool["function"]["strict"] is True
    else:
        assert "strict" not in tool["function"]


@pytest.mark.parametrize("tool", TOOL_DEFINITIONS, ids=TOOL_NAMES)
def test_description_tells_the_model_when_to_call(tool):
    """Schema quality moves accuracy more than model choice does.

    A one-line description is the single cheapest way to lose a tool call to the
    wrong tool, so the bar here is deliberately blunt: say something.
    """
    assert len(tool["function"]["description"]) > 80


def test_definitions_and_dispatch_agree():
    assert set(TOOL_NAMES) == set(TOOL_DISPATCH)


def test_every_dispatch_entry_is_callable(ctx):
    for name, fn in TOOL_DISPATCH.items():
        assert callable(fn), name
        assert inspect.iscoroutinefunction(fn), f"{name} must be awaitable"


def test_tool_order_is_fixed():
    """Ordering is part of the cache key.

    Groq halves the input rate on cached prefixes, and the cache is keyed on
    leading bytes — so reshuffling this list on a deploy quietly doubles the
    input cost of every conversation and reports nothing.
    """
    assert TOOL_NAMES == [
        "get_pantry",
        "add_pantry_items",
        "remove_pantry_item",
        "get_meal_plan",
        "suggest_meal_plan",
        "record_food_feedback",
        "get_user_metrics",
        "get_preparation_instructions",
        "search_foods",
        "offer_food_swap",
        "apply_pending_change",
        "get_shopping_list",
        "save_dietary_needs",
    ]


# ---------------------------------------------------------------------------
# Guardrails
# ---------------------------------------------------------------------------


def test_no_tool_reaches_blend_dosing():
    """Dosing is prescribed, never generated.

    The athlete blends carry quantities someone puts in their body. They come
    back verbatim from the deterministic helper on the athlete routes; no path
    through the assistant may compute or restate one.
    """
    source = inspect.getsource(chat_tools)
    imports = [line for line in source.splitlines() if line.lstrip().startswith(("import ", "from "))]

    assert not any("blend" in line for line in imports)
    assert not any("blend" in name for name in TOOL_DISPATCH)


def test_system_prompt_refuses_dosing():
    prompt = _system_text().lower()
    assert "dosing" in prompt
    assert "athlete" in prompt


def test_system_prompt_has_no_volatile_content():
    """A timestamp here would silently zero the cache hit rate.

    Nothing raises when the prefix changes every second — the bill just never
    comes down — so this is checked rather than trusted.
    """
    import re

    prompt = _system_text()

    assert _system_text() == prompt
    assert not re.search(r"\d{4}-\d{2}-\d{2}", prompt)
    assert not re.search(r"\d{2}:\d{2}:\d{2}", prompt)


def test_system_prompt_is_the_first_message():
    """Groq takes the system prompt as messages[0], not a top-level parameter.

    Sent as a parameter it is silently ignored rather than rejected: the
    assistant answers, with none of its rules applied.
    """
    message = system_message()

    assert message["role"] == "system"
    assert message["content"]


def test_system_prompt_forbids_emitting_tool_calls_as_text():
    """Smaller open models leak function syntax into visible output.

    A user seeing raw JSON where an answer should be is the most obvious way
    this feature looks broken, and the prompt is the cheapest place to fix it.
    """
    prompt = _system_text().lower()
    assert "tool call" in prompt or "function name" in prompt


def test_build_tools_does_not_reorder():
    assert build_tools() is TOOL_DEFINITIONS


# ---------------------------------------------------------------------------
# Failure is answered, not raised
# ---------------------------------------------------------------------------


def test_unknown_tool_answers_instead_of_raising(ctx):
    outcome = asyncio.run(run_tool("delete_everything", {}, ctx))

    assert outcome.ok is False
    assert "delete_everything" in outcome.result["message"]


def test_bad_arguments_answer_instead_of_raising(ctx):
    """The model must be told what it got wrong, precisely enough to retry."""
    outcome = asyncio.run(run_tool("remove_pantry_item", {"wrong_arg": "x"}, ctx))

    assert outcome.ok is False
    assert "remove_pantry_item" in outcome.summary


def test_tool_failure_answers_instead_of_raising(ctx):
    """ctx.db is None here, so the controller call fails inside the adapter."""
    outcome = asyncio.run(run_tool("get_pantry", {}, ctx))

    assert outcome.ok is False
    assert outcome.summary


# ---------------------------------------------------------------------------
# Token economy
# ---------------------------------------------------------------------------


def test_pantry_results_are_trimmed():
    """A full serialisation is mostly fields the model cannot act on.

    Every one of them is re-billed on the next turn, so the compaction is not
    tidiness — it is the running cost of the feature.
    """
    items = [
        {
            "id": "row-1",
            "food_id": "f1",
            "food_name": "Rice",
            "image_url": "https://example.com/rice.png",
            "role": "staple",
            "is_plannable": True,
            "quantity_grams": 2000.0,
            "unit": "kg",
            "purchased_at": "2026-08-01T00:00:00",
            "expires_at": "2027-08-01T00:00:00",
            "days_until_expiry": 335.0,
        }
    ]

    compacted = chat_tools._compact(items, chat_tools._PANTRY_FIELDS)[0]

    assert compacted["food_id"] == "f1"
    assert compacted["food_name"] == "Rice"
    assert "image_url" not in compacted
    assert "purchased_at" not in compacted
    assert "id" not in compacted


# ---------------------------------------------------------------------------
# Tool arguments arrive as text
# ---------------------------------------------------------------------------


class _Call:
    """The shape the SDK hands back for one tool call."""

    def __init__(self, arguments):
        self.function = type("fn", (), {"name": "get_pantry", "arguments": arguments})()


@pytest.mark.parametrize(
    "arguments, expected, has_problem",
    [
        ('{"food_id": "f1"}', {"food_id": "f1"}, False),
        ("{}", {}, False),
        ("", {}, False),
        (None, {}, False),
        ('{"food_id": ', None, True),
        ("not json at all", None, True),
        ('["a", "b"]', None, True),
        ('"a string"', None, True),
    ],
    ids=["object", "empty", "blank", "none", "truncated", "prose", "array", "scalar"],
)
def test_arguments_are_parsed_or_reported(arguments, expected, has_problem):
    """Arguments are a JSON string the model wrote, so they can be malformed.

    Unlike a block-based API where the provider hands over a parsed object, a
    truncated generation arrives here as text. Raising would end the turn; the
    model can recover if it is told what it produced.
    """
    from controllers.chat_controller import _arguments_of

    parsed, problem = _arguments_of(_Call(arguments))

    assert parsed == expected
    assert (problem is not None) == has_problem


@pytest.mark.parametrize(
    "response, expected",
    [
        ({"status": "success", "message": "ok", "payload": [1]}, (True, "ok", [1])),
        ({"status": "error", "message": "no", "payload": ""}, (False, "no", "")),
        ({"status": "warning", "message": "empty", "payload": ""}, (False, "empty", "")),
    ],
    ids=["success", "error", "warning"],
)
def test_unwrap_reads_the_envelope(response, expected):
    """A warning is not a success.

    It arrives with HTTP 200 and an empty payload, and treating it as data hands
    the model an empty list where the message was the whole answer.
    """
    assert chat_tools._unwrap(response) == expected
