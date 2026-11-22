"""The assistant's turn: talk to the model, run what it asks for, answer.

The loop here is the whole feature. Everything the model wants to do goes
through ``run_tool``, which goes through a controller that validates its own
input — so a confused model produces a refused write, not a corrupted pantry.

Failure is answered, never raised. A user who asked a question and got a 500 has
lost the conversation; a user who asked a question and got "I could not read
your pantry just now" has lost one turn.
"""

import json
import logging

from fastapi import status
from fastapi.responses import JSONResponse
from groq import (
    APIConnectionError,
    APIStatusError,
    NotFoundError,
    RateLimitError,
)
from sqlalchemy.orm import Session

from controllers.helpers import ai_usage
from controllers.helpers.chat_context import build_tools, system_message
from controllers.helpers.chat_tools import ToolContext, run_tool
from schemas.chat_schema import ChatActionRead, ChatRequest, ChatResponse, ChatTurnRead
from utils.groq_client import (
    CHAT_MAX_TOKENS,
    CHAT_MODEL,
    MAX_TOOL_ROUNDS,
    chat_tuning,
    get_client,
)

logger = logging.getLogger(__name__)


def _error(message: str, code: int = status.HTTP_500_INTERNAL_SERVER_ERROR) -> JSONResponse:
    return JSONResponse(
        status_code=code,
        content=ChatResponse(status="error", message=message, payload="").dict(),
    )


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


class ChatController:
    async def send(self, db: Session, request: ChatRequest, current_user: dict, authorization: str):
        """Answer one message, and record what answering it used."""
        meter = ai_usage.start()
        reply = await self._answer(db, request, current_user, authorization)
        ok = isinstance(reply, ChatResponse)
        actions = len(reply.payload.actions) if ok and not isinstance(reply.payload, str) else 0
        ai_usage.record(db, current_user["user_id"], CHAT_MODEL, meter, actions=actions, ok=ok)
        return reply

    async def _answer(self, db: Session, request: ChatRequest, current_user: dict, authorization: str):
        try:
            client = get_client()
        except RuntimeError as exc:
            logger.error("Assistant unavailable: %s", exc)
            return _error(
                "The assistant is not available right now.",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        ctx = ToolContext(db=db, current_user=current_user, authorization=authorization)

        messages: list[dict] = [
            system_message(),
            *(
                {"role": message.role, "content": message.content}
                for message in request.messages
            ),
        ]

        actions: list[ChatActionRead] = []
        pantry = None
        meal_plan = None
        reply = ""

        try:
            for _ in range(MAX_TOOL_ROUNDS):
                response = await client.chat.completions.create(
                    model=CHAT_MODEL,
                    max_tokens=CHAT_MAX_TOKENS,
                    messages=messages,
                    tools=build_tools(),
                    tool_choice="auto",
                    **chat_tuning(),
                )
                ai_usage.count(response)

                message = response.choices[0].message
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
                        actions.append(
                            ChatActionRead(
                                tool=call.function.name,
                                summary=f"{call.function.name} was called incorrectly",
                                ok=False,
                            )
                        )
                    else:
                        outcome = await run_tool(call.function.name, arguments, ctx)
                        outcome_result = outcome.result

                        actions.append(
                            ChatActionRead(
                                tool=call.function.name,
                                summary=outcome.summary,
                                ok=outcome.ok,
                                locked_feature=outcome.locked_feature,
                            )
                        )
                        if outcome.pantry is not None:
                            pantry = outcome.pantry
                        if outcome.meal_plan is not None:
                            meal_plan = outcome.meal_plan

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
            return _error("The assistant is misconfigured.", status.HTTP_503_SERVICE_UNAVAILABLE)
        except RateLimitError:
            logger.warning("Rate limited on chat")
            return _error(
                "The assistant is busy. Try again in a moment.",
                status.HTTP_429_TOO_MANY_REQUESTS,
            )
        except APIConnectionError:
            logger.exception("Could not reach the model")
            return _error(
                "Could not reach the assistant. Check your connection and try again.",
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except APIStatusError:
            logger.exception("Model returned an error")
            return _error("The assistant could not answer that.")
        except Exception:
            logger.exception("Unexpected chat failure")
            return _error("Something went wrong answering that.")

        if not reply:
            reply = "I'm not sure how to answer that one."

        return ChatResponse(
            status="success",
            message="ok",
            payload=ChatTurnRead(
                reply=reply,
                actions=actions,
                pantry=pantry,
                meal_plan=meal_plan,
            ),
        )
