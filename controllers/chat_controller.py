"""The assistant's turn: talk to the model, run what it asks for, answer.

The loop here is the whole feature. Everything the model wants to do goes
through ``run_tool``, which goes through a controller that validates its own
input — so a confused model produces a refused write, not a corrupted pantry.

One loop serves both endpoints. It yields what happens as it happens: ``send``
waits for the end and returns it, ``stream`` passes each step on.

Failure is answered, never raised. A user who asked a question and got a 500 has
lost the conversation; a user who asked a question and got "I could not read
your pantry just now" has lost one turn.
"""

import json
import logging
import os
from contextlib import aclosing
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import AsyncIterator, Optional

from fastapi import status
from fastapi.responses import JSONResponse
from groq import (
    APIConnectionError,
    APIStatusError,
    BadRequestError,
    NotFoundError,
    RateLimitError,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from controllers.helpers import ai_usage, chat_history
from controllers.helpers.chat_context import about_user, build_tools, system_message
from controllers.helpers.chat_tools import ToolContext, run_tool
from models.ai_usage_model import AiUsageModel
from schemas.chat_schema import (
    ChatActionRead,
    ChatRequest,
    ChatResponse,
    ChatTurnRead,
    ConversationDetail,
    ConversationSummary,
    SavedMessageRead,
)
from utils.groq_client import (
    CHAT_MAX_TOKENS,
    CHAT_MODEL,
    MAX_TOOL_ROUNDS,
    chat_tuning,
    get_client,
)
from utils.rate_limit import SlidingWindowLimiter

logger = logging.getLogger(__name__)

# How much of a conversation the model is shown. The app may send all of it;
# older messages are left out rather than refused, so a long chat keeps working.
HISTORY_MESSAGES = 30
HISTORY_CHARACTERS = 24_000


def _limit(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        logger.error("%s is not a number; using %s", name, default)
        return default


# Keyed on the person and not the address: phones on one mobile network share
# an address. Like every limiter here it lives in this process.
_per_minute = _limit("CHAT_PER_MINUTE", 10)
minute_limiter = SlidingWindowLimiter(_per_minute, 60) if _per_minute > 0 else None


def _error(message: str, code: int = status.HTTP_500_INTERNAL_SERVER_ERROR) -> JSONResponse:
    return JSONResponse(
        status_code=code,
        content=ChatResponse(status="error", message=message, payload="").dict(),
    )


def _too_many(db: Session, user_id: str) -> Optional[JSONResponse]:
    """A refusal if this person has sent too much, else None."""
    if minute_limiter and minute_limiter.check(str(user_id)) is not None:
        return _error(
            "That's a lot of messages at once. Give me a minute.", status.HTTP_429_TOO_MANY_REQUESTS
        )
    daily = _limit("CHAT_DAILY_LIMIT", 100)
    if daily > 0:
        # Counted from the usage records, so a restart does not reset it.
        used = db.scalar(select(func.count()).select_from(AiUsageModel).where(
            AiUsageModel.user_id == str(user_id),
            AiUsageModel.created_at >= datetime.utcnow() - timedelta(hours=24),
        ))
        if used >= daily:
            return _error(
                "You've reached the assistant's limit for today. Try again tomorrow.",
                status.HTTP_429_TOO_MANY_REQUESTS,
            )
    return None


def _latest(messages: list[dict]) -> list[dict]:
    """The end of a conversation, within the limits. Always the last message."""
    kept, size = [], 0
    for message in reversed(messages[-HISTORY_MESSAGES:]):
        size += len(message["content"])
        if kept and size > HISTORY_CHARACTERS:
            break
        kept.append(message)
    return kept[::-1]


def _arguments_of(tool_call) -> tuple[dict | None, str | None]:
    """Parse a tool call's arguments, which arrive as a JSON *string*.

    Unlike a block-based API, the arguments here are text the model generated,
    so they can be malformed. Returning the error rather than raising lets the
    model see what it produced and correct it on the next round.
    """
    raw = tool_call.function.arguments or "{}"
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        return None, f"arguments were not valid JSON ({exc})"

    if not isinstance(parsed, dict):
        return None, "arguments must be a JSON object"

    return parsed, None


async def _whole(client, request: dict) -> AsyncIterator[tuple[str, object]]:
    response = await client.chat.completions.create(**request)
    ai_usage.count(response)
    yield "message", response.choices[0].message


async def _in_pieces(client, request: dict) -> AsyncIterator[tuple[str, object]]:
    """The same answer as ``_whole``, with the text handed over as it is written.

    A tool call also comes in pieces: its name and id first, then its arguments
    a few characters at a time, told apart by index.
    """
    text: list[str] = []
    calls: dict[int, SimpleNamespace] = {}
    usage = None
    finished = False
    pieces = await client.chat.completions.create(**request, stream=True)
    try:
        async for chunk in pieces:
            usage = getattr(getattr(chunk, "x_groq", None), "usage", None) or usage
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                text.append(delta.content)
                yield "delta", delta.content
            for piece in delta.tool_calls or []:
                call = calls.setdefault(
                    piece.index,
                    SimpleNamespace(id=None, function=SimpleNamespace(name="", arguments="")),
                )
                call.id = piece.id or call.id
                if piece.function:
                    call.function.name += piece.function.name or ""
                    call.function.arguments += piece.function.arguments or ""
        finished = True
    finally:
        # Also when the user closes the app halfway: it was still used.
        ai_usage.count(SimpleNamespace(usage=usage))
        if not finished and hasattr(pieces, "close"):
            await pieces.close()  # so Groq stops writing an answer nobody reads
    yield "message", SimpleNamespace(
        content="".join(text), tool_calls=[calls[index] for index in sorted(calls)]
    )


def _event(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, default=str)}\n\n"


class ChatController:
    async def send(self, db: Session, request: ChatRequest, current_user: dict, authorization: str):
        """Answer one message, all at once."""
        answer = None
        async with aclosing(self._turn(db, request, current_user, authorization, _whole)) as turn:
            async for name, value in turn:
                if name == "end":
                    answer = value
        return answer

    async def stream(
        self, db: Session, request: ChatRequest, current_user: dict, authorization: str
    ) -> AsyncIterator[str]:
        """Answer one message as server-sent events.

        ``delta``   {"text"}: the next piece of the reply.
        ``action``  a ChatActionRead: a tool has run. Text shown before it was
                    the assistant thinking aloud; the reply starts again after.
        ``done``    a ChatTurnRead, exactly what /chat/send would have returned.
        ``error``   {"message", "status"}: instead of ``done``.
        """
        async with aclosing(self._turn(db, request, current_user, authorization, _in_pieces)) as turn:
            async for name, value in turn:
                if name == "delta":
                    yield _event("delta", {"text": value})
                elif name == "action":
                    yield _event("action", value.model_dump())
                elif isinstance(value, ChatResponse):
                    yield _event("done", value.payload.model_dump(mode="json"))
                else:
                    yield _event("error", {
                        "message": json.loads(value.body)["message"], "status": value.status_code,
                    })

    async def _turn(self, db, request, current_user, authorization, ask):
        """Check, answer, keep and count one message.

        Yields ("delta", text), ("action", ChatActionRead) and last ("end",
        response). The generators here are closed explicitly, inside out, so
        that a turn abandoned halfway is still counted before it is recorded.
        """
        user_id = current_user["user_id"]
        refusal = _too_many(db, user_id)
        if refusal is not None:
            yield "end", refusal
            return

        said = request.messages[-1].content
        if request.conversation_id:
            if chat_history.find(db, user_id, request.conversation_id) is None:
                yield "end", _error("That conversation was not found.", status.HTTP_404_NOT_FOUND)
                return
            # The saved copy is the record; the app only needs to send the new message.
            history = chat_history.last_messages(db, request.conversation_id, HISTORY_MESSAGES)
            history.append({"role": "user", "content": said})
        else:
            history = [{"role": m.role, "content": m.content} for m in request.messages]

        meter = ai_usage.start()
        answer = None
        try:
            async with aclosing(
                self._answer(db, _latest(history), current_user, authorization, ask)
            ) as steps:
                async for name, value in steps:
                    if name == "end":
                        answer = value
                    else:
                        yield name, value
        finally:
            ok = isinstance(answer, ChatResponse)
            ai_usage.record(
                db, user_id, CHAT_MODEL, meter,
                actions=len(answer.payload.actions) if ok else 0, ok=ok,
            )

        if ok and (request.save or request.conversation_id):
            turn = answer.payload
            try:
                turn.conversation_id = chat_history.add_turn(
                    db, user_id, request.conversation_id, said, turn.reply,
                    [action.model_dump() for action in turn.actions],
                )
            except Exception:
                # The answer is worth more than the record of it.
                db.rollback()
                logger.exception("Could not save a conversation")
        yield "end", answer

    async def _answer(self, db, history: list[dict], current_user: dict, authorization: str, ask):
        try:
            client = get_client()
        except RuntimeError as exc:
            logger.error("Assistant unavailable: %s", exc)
            yield "end", _error(
                "The assistant is not available right now.",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )
            return

        ctx = ToolContext(db=db, current_user=current_user, authorization=authorization)

        messages: list[dict] = [
            system_message(),
            *history[:-1],
            about_user(db, current_user["user_id"]),
            history[-1],
        ]

        actions: list[ChatActionRead] = []
        pantry = None
        meal_plan = None
        pending_change = None
        reply = ""
        may_retry = True

        try:
            for _ in range(MAX_TOOL_ROUNDS):
                message = None
                try:
                    async with aclosing(ask(client, {
                        "model": CHAT_MODEL,
                        "max_tokens": CHAT_MAX_TOKENS,
                        "messages": messages,
                        "tools": build_tools(),
                        "tool_choice": "auto",
                        **chat_tuning(),
                    })) as parts:
                        async for name, value in parts:
                            if name == "message":
                                message = value
                            else:
                                yield name, value
                except BadRequestError as exc:
                    # Groq refuses a tool call that does not fit its schema. It
                    # is the model's slip, and asking again usually gets a good one.
                    if may_retry and "tool_use_failed" in str(exc):
                        may_retry = False
                        logger.warning("Model wrote an invalid tool call; asking again")
                        continue
                    raise

                tool_calls = message.tool_calls or []

                if not tool_calls:
                    reply = (message.content or "").strip()
                    break

                # The assistant turn has to go back before its results, and it
                # has to carry the tool_calls — a result whose call is missing
                # from the history is rejected by the API, not ignored.
                messages.append(
                    {
                        "role": "assistant",
                        "content": message.content or "",
                        "tool_calls": [
                            {
                                "id": call.id,
                                "type": "function",
                                "function": {
                                    "name": call.function.name,
                                    "arguments": call.function.arguments,
                                },
                            }
                            for call in tool_calls
                        ],
                    }
                )

                # One message per result, each tied back by tool_call_id. Every
                # call must get an answer, including the ones that failed —
                # a missing result stalls the next round.
                for call in tool_calls:
                    arguments, problem = _arguments_of(call)

                    if problem is not None:
                        logger.warning("Malformed arguments for %s: %s", call.function.name, problem)
                        outcome_result = {
                            "ok": False,
                            "message": f"{call.function.name}: {problem}",
                        }
                        action = ChatActionRead(
                            tool=call.function.name,
                            summary=f"{call.function.name} was called incorrectly",
                            ok=False,
                        )
                    else:
                        outcome = await run_tool(call.function.name, arguments, ctx)
                        outcome_result = outcome.result
                        action = ChatActionRead(
                            tool=call.function.name,
                            summary=outcome.summary,
                            ok=outcome.ok,
                            locked_feature=outcome.locked_feature,
                        )
                        if outcome.pantry is not None:
                            pantry = outcome.pantry
                        if outcome.meal_plan is not None:
                            meal_plan = outcome.meal_plan
                        if outcome.pending_change is not None:
                            pending_change = outcome.pending_change

                    actions.append(action)
                    yield "action", action
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "name": call.function.name,
                            "content": json.dumps(outcome_result, default=str),
                        }
                    )
            else:
                # Ran out of rounds still calling tools. Say so rather than
                # returning an empty bubble.
                logger.warning(
                    "Chat hit the tool-round ceiling for user %s",
                    current_user.get("user_id"),
                )
                reply = (
                    "That turned into more steps than I can work through at once. "
                    "Could you ask for one part of it?"
                )

        except NotFoundError:
            logger.exception("Model %s not found", CHAT_MODEL)
            yield "end", _error("The assistant is misconfigured.", status.HTTP_503_SERVICE_UNAVAILABLE)
            return
        except RateLimitError:
            logger.warning("Rate limited on chat")
            yield "end", _error(
                "The assistant is busy. Try again in a moment.",
                status.HTTP_429_TOO_MANY_REQUESTS,
            )
            return
        except APIConnectionError:
            logger.exception("Could not reach the model")
            yield "end", _error(
                "Could not reach the assistant. Check your connection and try again.",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )
            return
        except APIStatusError:
            logger.exception("Model returned an error")
            yield "end", _error("The assistant could not answer that.")
            return
        except Exception:
            logger.exception("Unexpected chat failure")
            yield "end", _error("Something went wrong answering that.")
            return

        yield "end", ChatResponse(
            status="success",
            message="ok",
            payload=ChatTurnRead(
                reply=reply or "I'm not sure how to answer that one.",
                actions=actions,
                pantry=pantry,
                meal_plan=meal_plan,
                pending_change=pending_change,
            ),
        )

    # ── Saved conversations ──────────────────────────────────────────────────

    def conversations(self, db: Session, current_user: dict) -> list[ConversationSummary]:
        return [
            ConversationSummary.model_validate(row)
            for row in chat_history.recent(db, current_user["user_id"])
        ]

    def conversation(
        self, db: Session, conversation_id: str, current_user: dict
    ) -> Optional[ConversationDetail]:
        row = chat_history.find(db, current_user["user_id"], conversation_id)
        if row is None:
            return None
        return ConversationDetail(
            **ConversationSummary.model_validate(row).model_dump(),
            messages=[SavedMessageRead.model_validate(message) for message in row.messages],
        )

    def delete_conversation(self, db: Session, conversation_id: str, current_user: dict) -> bool:
        row = chat_history.find(db, current_user["user_id"], conversation_id)
        if row is None:
            return False
        db.delete(row)
        db.commit()
        return True
