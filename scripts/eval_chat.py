"""Ask the assistant a fixed set of questions and see what it does.

For choosing a model or changing the prompt: run it before and after. It checks
which tools were called, with what, and a few things a reply must or must not
say. It does not judge how well a reply is written; --show prints them to read.

    python scripts/eval_chat.py                    all questions, CHAT_MODEL
    python scripts/eval_chat.py --only swap        ids containing "swap"
    python scripts/eval_chat.py --repeat 3         three times each: models vary
    CHAT_MODEL=... python scripts/eval_chat.py     another model

It calls Groq with GROQ_API_KEY and is billed. Everything else is made up: each
question gets its own in-memory database, never the one in .env.

The questions are in evals/chat_cases.json. Every message in "turns" is sent,
and the checks apply to what happened after the last one:

    calls      tools that must be called
    never      tools that must not be
    args       arguments a tool must have been given; a list must contain these
    reply      a pattern the reply must match
    reply_not  a pattern it must not
"""

import argparse
import asyncio
import json
import logging
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

CASES = ROOT / "evals" / "chat_cases.json"
USER = {"user_id": "eval-user", "role": "admin", "username": "wanjiru"}  # admin: every paid tool is open

# Grams at home, by food name.
PANTRY = {
    "Rice (White, Raw)": 2000, "Kidney Beans (Dry)": 1000, "Maize Flour (Unga)": 1500,
    "Tomato": 300, "Onion": 400, "Whole Milk": 1000, "Eggs": 360,
}


def new_database():
    """An empty database in memory, with the catalogue and one person in it."""
    from sqlalchemy import create_engine, event
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    import models  # noqa: F401  registers every table
    from models.calorie_model import CalorieModel
    from models.food_model import FoodModel
    from models.models import Base
    from models.pantry_item_model import PantryItemModel
    from models.user_metrics_model import UserMetricsModel
    from models.user_model import UserModel

    engine = create_engine(
        "sqlite+pysqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine)
    db = sessionmaker(bind=engine)()

    foods = json.loads((ROOT / "scripts" / "data" / "foods.json").read_text())["foods"]
    columns = {column.key for column in FoodModel.__mapper__.column_attrs}
    ids = {}
    for food in foods:
        ids[food["name"]] = food["id"]
        db.add(FoodModel(**{k: v for k, v in food.items() if k in columns}))
        db.add(CalorieModel(food_id=food["id"], total=food["calories"]["total"],
                            breakdown=food["calories"]["breakdown"]))
    user_id = USER["user_id"]
    db.add(UserModel(id=user_id, username=USER["username"], email="eval@example.com", role="admin"))
    db.add(UserMetricsModel(
        user_id=user_id, gender="female", age=30, weight_kg=70, height_cm=168,
        body_fat_percentage=25, activity_level="moderately_active", calculated_tdee=2100, is_current=True,
    ))
    for name, grams in PANTRY.items():
        db.add(PantryItemModel(user_id=user_id, food_id=ids[name], quantity_grams=grams, unit="g"))
    db.commit()
    return db


async def save_a_plan(db, authorization: str) -> None:
    from controllers.new_meal_plan_controller import MealPlanController
    from schemas.meal_plan_schema import DayMealPlan, MealPlanCreate, MealPlanPreferences

    planner = MealPlanController()
    suggested = await planner.suggest_meal_plan(
        MealPlanPreferences(body_goal="MAINTENANCE"), db, authorization
    )
    week = [DayMealPlan.model_validate(day) for day in suggested["payload"]["meal_plan"]]
    planner.create_meal_plan(MealPlanCreate(meal_plan=week), db, authorization)


def problems_with(case: dict, calls: list[tuple[str, dict]], reply: str) -> list[str]:
    """What the assistant got wrong; empty when it did what was expected."""
    called = [name for name, _ in calls]
    problems = [f"did not call {name}" for name in case.get("calls", []) if name not in called]
    problems += [f"called {name}" for name in case.get("never", []) if name in called]
    for tool, wanted in case.get("args", {}).items():
        given = [arguments for name, arguments in calls if name == tool]
        if given and not any(_fits(arguments, wanted) for arguments in given):
            problems.append(f"{tool} was given {json.dumps(given[-1])}, not {json.dumps(wanted)}")
    if "reply" in case and not re.search(case["reply"], reply, re.I):
        problems.append(f"reply does not match /{case['reply']}/")
    if "reply_not" in case and re.search(case["reply_not"], reply, re.I):
        problems.append(f"reply matches /{case['reply_not']}/")
    return problems


def _fits(given: dict, wanted: dict) -> bool:
    return all(
        set(value) <= set(given.get(key) or []) if isinstance(value, list) else given.get(key) == value
        for key, value in wanted.items()
    )


async def run_case(case: dict) -> tuple[list[str], list[tuple[str, dict]], str]:
    from controllers import chat_controller
    from schemas.chat_schema import ChatRequest, ChatResponse
    from utils.jwt_utils import create_access_token

    db = new_database()
    try:
        authorization = f"Bearer {create_access_token(USER)}"
        if not case.get("no_plan"):
            await save_a_plan(db, authorization)

        calls, conversation_id, reply = db.info.setdefault("eval_calls", []), None, ""
        for said in case["turns"]:
            calls.clear()
            answer = await chat_controller.ChatController().send(
                db,
                ChatRequest(messages=[{"role": "user", "content": said}],
                            conversation_id=conversation_id, save=True),
                USER, authorization,
            )
            if not isinstance(answer, ChatResponse):
                return [f"no answer: {json.loads(answer.body)['message']}"], list(calls), ""
            conversation_id, reply = answer.payload.conversation_id, answer.payload.reply
        return problems_with(case, calls, reply), list(calls), reply
    finally:
        db.close()


def watch_tools() -> None:
    """Note every tool call on the database session of the question that made it."""
    from controllers import chat_controller
    from controllers.helpers.chat_tools import run_tool

    async def noted(name, arguments, ctx):
        ctx.db.info.setdefault("eval_calls", []).append((name, arguments))
        return await run_tool(name, arguments, ctx)

    chat_controller.run_tool = noted
    chat_controller.minute_limiter = None


async def run(cases: list[dict], repeat: int, at_once: int, show: bool) -> int:
    watch_tools()
    gate = asyncio.Semaphore(at_once)

    async def one(case):
        async with gate:
            return case, await run_case(case)

    failed = 0
    for done in asyncio.as_completed([one(case) for case in cases for _ in range(repeat)]):
        case, (problems, calls, reply) = await done
        failed += bool(problems)
        print(f"{'FAIL' if problems else 'ok  '} {case['id']}")
        for problem in problems:
            print(f"       {problem}")
        if show or problems:
            print(f"       tools: {', '.join(name for name, _ in calls) or 'none'}")
            print(f"       reply: {reply}")
    total = len(cases) * repeat
    print(f"\n{total - failed} of {total} as expected")
    return 1 if failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Ask the assistant a fixed set of questions.")
    parser.add_argument("--only", default="", help="run ids containing this")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--at-once", type=int, default=3, help="lower it if Groq rate limits you")
    parser.add_argument("--show", action="store_true", help="print every reply")
    args = parser.parse_args()

    from dotenv import load_dotenv

    # Set before .env is read, which does not override them.
    os.environ["DATABASE_URL"] = "sqlite://"
    os.environ["ACCESS_SECRET"] = "eval-only-secret-that-signs-nothing-real"
    os.environ["CHAT_DAILY_LIMIT"] = "0"
    load_dotenv(ROOT / ".env")
    if not os.getenv("GROQ_API_KEY"):
        print("GROQ_API_KEY is not set.")
        return 2
    logging.basicConfig(level=logging.ERROR)

    # The made-up person is an admin; the real check would look them up elsewhere.
    from utils import current_role
    current_role.stored_role = lambda user_id: "admin"

    cases = [case for case in json.loads(CASES.read_text()) if args.only in case["id"]]
    return asyncio.run(run(cases, args.repeat, args.at_once, args.show))


if __name__ == "__main__":
    sys.exit(main())
