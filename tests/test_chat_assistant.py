"""The assistant beyond one tool: offers and answers, streaming, saved
conversations, what it is told about the person, and its limits.

The model is faked throughout; everything it calls is real.
"""

import asyncio
import json
import types
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from groq import BadRequestError

from controllers import chat_controller
from controllers.chat_controller import ChatController
from controllers.helpers import chat_history, chat_tools, local_time, plan_edits
from controllers.helpers.chat_context import about_user
from controllers.helpers.chat_tools import ToolContext, run_tool
from controllers.helpers.feature_access import Access
from controllers.helpers.shopping_list import shopping_list
from models.ai_usage_model import AiUsageModel
from models.athlete_profile_model import AthleteProfileModel
from models.chat_model import ChatConversationModel, ChatMessageModel, ChatPendingChangeModel
from models.dietary_profile_model import DietaryProfileModel
from models.food_ingredient_model import FoodIngredientModel
from models.household_model import HouseholdMemberModel, HouseholdModel
from models.meal_plan_model import MealPlanModel
from models.meal_plan_share_model import MealPlanShareModel
from models.pantry_item_model import PantryItemModel
from models.user_model import UserModel
from routes import chat_routes
from schemas.chat_schema import ChatRequest
from schemas.meal_plan_schema import MealPlanUpdate
from scripts import eval_chat
from tests.test_chat_tool_behaviour import CATALOGUE, db, food_id  # noqa: F401  fixture
from utils.auth_dependency import get_current_user
from utils.enums import ShareRole, ShareStatus
from utils.jwt_utils import create_access_token
from utils.rate_limit import SlidingWindowLimiter

FRIDAY = datetime(2026, 12, 25, 18)
ME = {"user_id": "u1", "role": "user"}


@pytest.fixture(autouse=True)
def friday_evening(monkeypatch):
    monkeypatch.setattr(local_time, "local_now", lambda: FRIDAY)
    monkeypatch.setattr("controllers.helpers.chat_context.local_now", lambda: FRIDAY)
    monkeypatch.setattr(chat_tools, "access_for", lambda db, user_id, feature: Access.FULL)
    monkeypatch.setattr(chat_controller, "minute_limiter", None)


@pytest.fixture
def token():
    return f"Bearer {create_access_token(ME)}"


@pytest.fixture
def turn(db, token):  # noqa: F811
    """Start a message from the user; returns a way to call tools within it."""
    def start():
        ctx = ToolContext(db=db, current_user=ME, authorization=token)
        return lambda name, **arguments: asyncio.run(run_tool(name, arguments, ctx))
    return start


def suggest(call, **overrides):
    outcome = call("suggest_meal_plan", **{
        "body_goal": "MAINTENANCE", "days": 7, "calorie_target": None, "allergies": [],
        "dietary_restrictions": [], "medical_conditions": [], "source": "LIBRARY", **overrides,
    })
    assert outcome.ok, outcome.summary
    return outcome


def save_week(turn):
    offered = suggest(turn())
    assert turn()("apply_pending_change", change_id=offered.pending_change["id"]).ok


def saved_days(turn):
    outcome = turn()("get_meal_plan")
    assert outcome.ok, outcome.summary
    return {day["day"]: day for day in outcome.result["days"]}


def menu(days):
    """Every dish and its grams. Macros are left out: the planner rounds them as
    it goes and a saved plan works them out afresh, so they differ in the decimals."""
    return [(d["day"], meal, dish["food_name"], dish["grams"], pytest.approx(dish["kcal"], abs=0.6))
            for d in days for meal in plan_edits.MEALS for dish in d[meal]]


# ── Saving a plan ────────────────────────────────────────────────────────────


def test_a_plan_is_saved_only_after_the_user_answers(db, turn):  # noqa: F811
    call = turn()
    offered = suggest(call)
    too_soon = call("apply_pending_change", change_id=offered.pending_change["id"])
    assert too_soon.ok is False and db.query(MealPlanModel).count() == 0

    done = turn()("apply_pending_change", change_id=offered.pending_change["id"])
    assert done.ok, done.summary
    assert menu(saved_days(turn).values()) == menu(offered.result["days"])
    # Saying yes twice saves once.
    assert turn()("apply_pending_change", change_id=offered.pending_change["id"]).ok is False


def test_a_short_plan_leaves_the_other_days_alone(turn):
    save_week(turn)
    before = saved_days(turn)
    offered = suggest(turn(), days=2, calorie_target=1500)
    assert turn()("apply_pending_change", change_id=offered.pending_change["id"]).ok

    after = saved_days(turn)
    assert len(after) == 7
    assert menu([after["Friday"], after["Saturday"]]) == menu(offered.result["days"])
    for day in ("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday"):
        assert after[day] == before[day]


def test_only_the_latest_offer_can_be_accepted(turn):
    first, second = suggest(turn()), suggest(turn(), days=2)
    assert turn()("apply_pending_change", change_id=first.pending_change["id"]).ok is False
    assert turn()("apply_pending_change", change_id=second.pending_change["id"]).ok


def test_an_old_offer_lapses(db, turn):  # noqa: F811
    offered = suggest(turn())
    db.query(ChatPendingChangeModel).one().created_at = datetime.utcnow() - timedelta(hours=2)
    db.commit()
    assert turn()("apply_pending_change", change_id=offered.pending_change["id"]).ok is False


def test_a_family_plan_is_not_touched(db, turn):  # noqa: F811
    save_week(turn)
    offered = suggest(turn())
    db.query(MealPlanModel).one().plan_type = "FAMILY"
    db.commit()
    outcome = turn()("apply_pending_change", change_id=offered.pending_change["id"])
    assert outcome.ok is False and "Family screen" in outcome.summary


# ── Swapping a dish ──────────────────────────────────────────────────────────


def offer_swap(turn, new_name, allergies=()):
    """Offer to replace the first dish of Monday's supper."""
    dish = saved_days(turn)["Monday"]["supper"][0]
    return dish, turn()("offer_food_swap", day="Monday", meal="supper", food_id=dish["food_id"],
                        new_food_id=food_id(new_name), allergies=list(allergies))


def test_a_swap_keeps_the_calories_and_changes_one_dish(turn):
    save_week(turn)
    before = saved_days(turn)
    old, offered = offer_swap(turn, "Samosa")
    assert offered.ok, offered.summary
    assert saved_days(turn) == before  # only offered

    assert turn()("apply_pending_change", change_id=offered.pending_change["id"]).ok
    after = saved_days(turn)
    new = after["Monday"]["supper"][0]
    assert new["food_name"] == "Samosa"
    if plan_edits.MIN_GRAMS < new["grams"] < plan_edits.MAX_GRAMS:
        assert new["kcal"] == pytest.approx(old["kcal"], rel=0.02)
    kcal = sum(dish["kcal"] for meal in plan_edits.MEALS for dish in after["Monday"][meal])
    assert after["Monday"]["total_kcal"] == pytest.approx(kcal, abs=0.5)
    assert after["Monday"]["supper"][1:] == before["Monday"]["supper"][1:]
    assert {d: v for d, v in after.items() if d != "Monday"} == {
        d: v for d, v in before.items() if d != "Monday"}


@pytest.mark.parametrize("saved, stated", [(["dairy"], []), ([], ["dairy"])])
def test_a_swap_to_something_they_are_allergic_to_is_refused(db, turn, saved, stated):  # noqa: F811
    save_week(turn)
    db.add(DietaryProfileModel(user_id="u1", allergies=saved))
    db.commit()
    _, outcome = offer_swap(turn, "Yogurt (Plain)", stated)
    assert outcome.ok is False and "dairy" in outcome.summary and outcome.pending_change is None


def test_a_swap_off_their_diet_is_flagged(db, turn):  # noqa: F811
    save_week(turn)
    db.add(DietaryProfileModel(user_id="u1", dietary_restrictions=["vegan"]))
    db.commit()
    _, outcome = offer_swap(turn, "Beef (Cooked)")
    assert "vegan" in outcome.result["warning"]


def test_an_ingredient_cannot_be_put_on_a_plate(turn):
    save_week(turn)
    assert offer_swap(turn, "Wheat Flour")[1].ok is False


def test_a_swap_is_refused_if_the_plan_moved_on(db, turn, token):  # noqa: F811
    save_week(turn)
    _, stale = offer_swap(turn, "Samosa")
    # The dish leaves Monday's supper in the app before the user says yes.
    controller = chat_tools.meal_plan_controller
    week = controller.get_user_meal_plan(db, token)["payload"]["meal_plan"]
    next(day for day in week if day["day"] == "Monday")["meal_plan"]["supper"].pop(0)
    controller.update_user_meal_plan(db, MealPlanUpdate(meal_plan=week), token)
    before = saved_days(turn)

    outcome = turn()("apply_pending_change", change_id=stale.pending_change["id"])
    assert outcome.ok is False and outcome.summary.startswith("That food is not in")
    assert saved_days(turn) == before


def test_a_shared_plan_is_read_but_not_changed(db, turn, token):  # noqa: F811
    save_week(turn)
    plan = db.query(MealPlanModel).one()
    db.add(UserModel(id="owner", username="ben", email="ben@x.ke"))
    db.flush()
    plan.user_id = "owner"
    db.add(MealPlanShareModel(meal_plan_id=plan.id, user_id="u1", invited_by="owner",
                              status=ShareStatus.ACCEPTED.value, role=ShareRole.VIEWER.value))
    db.get(UserModel, "u1").active_meal_plan_id = plan.id
    db.commit()

    read = turn()("get_meal_plan")
    assert read.ok and read.result["shared_by"] == "ben"
    _, outcome = offer_swap(turn, "Samosa")
    assert outcome.ok is False and "ben's plan" in outcome.summary


# ── Pantry plans and shopping ────────────────────────────────────────────────


def stock(db, **grams):  # noqa: F811
    for name, amount in grams.items():
        db.add(PantryItemModel(user_id="u1", food_id=food_id(name), quantity_grams=amount, unit="g"))
    db.commit()


def test_a_pantry_plan_uses_only_what_is_at_home_from_today(db, turn, monkeypatch):  # noqa: F811
    monkeypatch.setattr("controllers.new_meal_plan_controller.ensure_pantry_access",
                        lambda db, user_id, role=None: types.SimpleNamespace(holder_id=user_id))
    monkeypatch.setattr("controllers.new_meal_plan_controller.access_for",
                        lambda *args, **kwargs: Access.FULL)
    at_home = {"Ugali (Maize Meal)": 1500, "Beef (Cooked)": 600, "Kale (Sukuma Wiki)": 600}
    stock(db, **at_home)

    outcome = suggest(turn(), source="PANTRY", days=2)
    days = outcome.result["days"]
    assert [day["day"] for day in days] == ["Friday", "Saturday"]
    served = {dish["food_name"] for day in days for meal in plan_edits.MEALS for dish in day[meal]}
    assert served and served <= set(at_home)
    # Stock is spent from today and not from a Sunday nobody asked about.
    assert days[0]["lunch"] or days[0]["supper"]
    assert outcome.result["to_buy"]


def test_a_locked_pantry_plan_offers_the_upgrade(turn):
    outcome = turn()("suggest_meal_plan", body_goal="MAINTENANCE", source="PANTRY")
    assert outcome.ok is False
    assert outcome.locked_feature == "pantry" and outcome.result["locked"] is True


def serving(name, grams, **extra):
    return {"id": food_id(name), "grams": grams, **extra}


def a_day(*dishes):
    return {"day": "Friday", "meal_plan": {"lunch": list(dishes)}}


def bought(db, *days):  # noqa: F811
    return {line["food_name"]: line["grams"] for line in shopping_list(db, "u1", list(days))}


def test_shopping_takes_off_what_is_at_home_once(db):  # noqa: F811
    stock(db, Mango=150)
    assert bought(db, a_day(serving("Mango", 100)), a_day(serving("Mango", 100))) == {"Mango": 50}
    assert bought(db, a_day(serving("Mango", 100))) == {}


def test_shopping_lists_ingredients_and_not_the_dish(db):  # noqa: F811
    reference = next(f for f in CATALOGUE if f["name"] == "Mandazi")["reference_portion_grams"]
    for name, share in (("Wheat Flour", 0.6), ("Sugar", 0.1)):
        db.add(FoodIngredientModel(food_id=food_id("Mandazi"), ingredient_id=food_id(name),
                                   grams_per_reference=share * reference, optional=False))
    stock(db, Sugar=1000)
    assert bought(db, a_day(serving("Mandazi", 200))) == {"Wheat Flour": 120}


def test_shopping_for_a_family_covers_everyone(db):  # noqa: F811
    shares = [
        {"member_id": "a", "name": "A", "grams": 100, "calories": 1},
        {"member_id": "b", "name": "B", "grams": 60, "calories": 1,
         "swap": {"food_id": food_id("Guava"), "name": "Guava", "grams": 80}},
    ]
    assert bought(db, a_day(serving("Mango", 100, member_portions=shares))) == {"Mango": 100, "Guava": 80}


def test_the_shopping_tool_covers_the_days_asked_for(turn):
    assert turn()("get_shopping_list", days=2).ok is False  # no plan yet
    save_week(turn)
    outcome = turn()("get_shopping_list", days=2)
    assert outcome.ok and set(outcome.result["for_days"]) == {"Friday", "Saturday"}
    assert outcome.result["to_buy"]


# ── What the model is told about the person ──────────────────────────────────


def test_the_note_has_the_date_and_what_is_saved(db, turn):  # noqa: F811
    assert "Allergies: none saved" in about_user(db, "u1")["content"]
    db.add(AthleteProfileModel(user_id="u1", body_goal="WEIGHT_LOSS"))
    db.add(DietaryProfileModel(user_id="u1", allergies=["dairy"]))
    household = HouseholdModel(owner_id="u1", name="Home")
    household.members = [HouseholdMemberModel(display_name="Secretname", allergies=["eggs"], weight_kg=41.5)]
    db.add(household)
    db.commit()
    offered = suggest(turn())

    note = about_user(db, "u1")["content"]
    for expected in ("Friday 25 December 2026, evening", "WEIGHT_LOSS", "Allergies: dairy",
                     "Household of 1. Allergies among them: eggs", offered.pending_change["id"]):
        assert expected in note
    # Body measurements and relatives' names are not needed, so not sent.
    # The id is random, so it could hold any two digits.
    note = note.replace(offered.pending_change["id"], "")
    for private in ("Secretname", "41.5", "2500", "75"):
        assert private not in note


# ── The conversation loop ────────────────────────────────────────────────────


def usage(prompt=100, completion=20):
    return types.SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion)


def says(text):
    return {"content": text}


def calls_tool(name, **arguments):
    return {"content": "Let me look.", "call": (name, json.dumps(arguments))}


class FakeModel:
    """Gives scripted answers, whole or in pieces, and keeps what it was sent."""

    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

    async def create(self, stream=False, **request):
        self.requests.append({**request, "messages": list(request["messages"])})
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return self.pieces(answer) if stream else self.whole(answer)

    def whole(self, answer):
        calls = None
        if "call" in answer:
            name, arguments = answer["call"]
            calls = [types.SimpleNamespace(
                id="c1", function=types.SimpleNamespace(name=name, arguments=arguments))]
        message = types.SimpleNamespace(content=answer["content"], tool_calls=calls)
        return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)], usage=usage())

    async def pieces(self, answer):
        def chunk(content=None, calls=None, final=False):
            delta = types.SimpleNamespace(content=content, tool_calls=calls)
            return types.SimpleNamespace(
                choices=[types.SimpleNamespace(delta=delta)],
                x_groq=types.SimpleNamespace(usage=usage()) if final else None)

        def call(id=None, name=None, arguments=None):
            return [types.SimpleNamespace(index=0, id=id, function=types.SimpleNamespace(
                name=name, arguments=arguments))]

        for word in answer["content"].split(" "):
            yield chunk(content=word + " ")
        if "call" in answer:
            name, arguments = answer["call"]
            yield chunk(calls=call("c1", name, ""))
            yield chunk(calls=call(arguments=arguments[:5]))
            yield chunk(calls=call(arguments=arguments[5:]))
        yield chunk(final=True)


@pytest.fixture
def model(monkeypatch):
    def script(*answers):
        fake = FakeModel(*answers)
        monkeypatch.setattr(chat_controller, "get_client", lambda: fake)
        return fake
    return script


def send(db, token, text="Hello", **options):  # noqa: F811
    messages = options.pop("messages", [{"role": "user", "content": text}])
    return asyncio.run(ChatController().send(db, ChatRequest(messages=messages, **options), ME, token))


def stream(db, token, text="Hello", **options):  # noqa: F811
    async def collect():
        request = ChatRequest(messages=[{"role": "user", "content": text}], **options)
        return [event async for event in ChatController().stream(db, request, ME, token)]

    events = []
    for raw in asyncio.run(collect()):
        name, data = raw.strip().split("\n")
        events.append((name.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


def test_streaming_ends_with_what_send_would_have_returned(db, token, model):  # noqa: F811
    script = (calls_tool("search_foods", queries=["rice"]), says("You have rice."))
    model(*script)
    whole = send(db, token).payload.model_dump(mode="json")
    model(*script)
    events = stream(db, token)

    names = [name for name, _ in events]
    assert names[-1] == "done" and names.count("action") == 1
    assert events[-1][1] == whole
    after_tool = events[names.index("action") + 1:-1]
    assert "".join(data["text"] for _, data in after_tool).strip() == "You have rice."
    # Counted alike, however it was delivered.
    rows = db.query(AiUsageModel).all()
    assert [(r.requests, r.prompt_tokens, r.completion_tokens, r.actions, r.ok) for r in rows] == [
        (2, 200, 40, 1, True)] * 2


def test_a_stream_that_fails_says_so(db, token, model):  # noqa: F811
    model(RuntimeError("boom"))
    assert stream(db, token) == [
        ("error", {"message": "Something went wrong answering that.", "status": 500})]


def test_leaving_a_stream_early_is_still_counted(db, token, model):  # noqa: F811
    model(says("a long answer"))

    async def hang_up(message):
        if message.get("body"):
            raise OSError("gone")

    async def leave():
        request = ChatRequest(messages=[{"role": "user", "content": "Hi"}], save=True)
        response = chat_routes._EventStream(ChatController().stream(db, request, ME, token))
        with pytest.raises(OSError):
            await response.stream_response(hang_up)
        # Recorded by now, not whenever the generator is collected.
        row = db.query(AiUsageModel).one()
        assert (row.requests, row.ok) == (1, False)

    asyncio.run(leave())
    assert db.query(ChatMessageModel).count() == 0  # half an answer is not kept


def test_an_invalid_tool_call_is_asked_for_again_once(db, token, model):  # noqa: F811
    def bad():
        response = httpx.Response(400, request=httpx.Request("POST", "https://x"))
        return BadRequestError("tool_use_failed", response=response, body=None)

    model(bad(), says("Here you go."))
    assert send(db, token).payload.reply == "Here you go."
    model(bad(), bad())
    assert send(db, token).status_code == 500


def test_the_note_sits_just_before_the_latest_message(db, token, model):  # noqa: F811
    fake = model(says("Hi"))
    send(db, token, messages=[
        {"role": "user", "content": "one"}, {"role": "assistant", "content": "two"},
        {"role": "user", "content": "three"}])
    sent = fake.requests[0]["messages"]
    assert [m["role"] for m in sent] == ["system", "user", "assistant", "system", "user"]
    assert "About this user" in sent[3]["content"] and sent[4]["content"] == "three"


def test_long_conversations_are_shortened_not_refused(db, token, model):  # noqa: F811
    fake = model(says("ok"), says("ok"))
    send(db, token, messages=[{"role": "user", "content": str(i)} for i in range(500)])
    kept = [m["content"] for m in fake.requests[0]["messages"] if m["role"] == "user"]
    assert kept == [str(i) for i in range(500 - chat_controller.HISTORY_MESSAGES, 500)]

    send(db, token, messages=[{"role": "user", "content": "x" * 15000}] * 3)
    assert len([m for m in fake.requests[1]["messages"] if m["role"] == "user"]) == 1


# ── Limits ───────────────────────────────────────────────────────────────────


def test_too_many_messages_in_a_minute(db, token, model, monkeypatch):  # noqa: F811
    monkeypatch.setattr(chat_controller, "minute_limiter", SlidingWindowLimiter(2, 60))
    fake = model(says("1"), says("2"), says("3"))
    assert send(db, token).status == send(db, token).status == "success"
    assert send(db, token).status_code == 429
    assert len(fake.requests) == 2  # the third never reached the model


def test_too_many_messages_in_a_day(db, token, model, monkeypatch):  # noqa: F811
    monkeypatch.setenv("CHAT_DAILY_LIMIT", "2")
    now = datetime.utcnow()
    for ago in (timedelta(hours=1), timedelta(hours=30)):
        db.add(AiUsageModel(user_id="u1", model="m", requests=1, created_at=now - ago))
    db.commit()
    model(says("ok"), says("ok"))
    assert send(db, token).status == "success"
    assert send(db, token).status_code == 429
    monkeypatch.setenv("CHAT_DAILY_LIMIT", "0")
    assert send(db, token).status == "success"


# ── Saved conversations ──────────────────────────────────────────────────────


def test_nothing_is_kept_unless_asked(db, token, model):  # noqa: F811
    model(says("Hi"))
    assert send(db, token).payload.conversation_id is None
    assert db.query(ChatConversationModel).count() == 0


def test_a_saved_conversation_is_continued_from_the_server(db, token, model):  # noqa: F811
    fake = model(says("Noted."), says("No fish."))
    first = send(db, token, "I am allergic to fish", save=True).payload.conversation_id
    again = send(db, token, "What did I say?", conversation_id=first).payload.conversation_id
    assert again == first
    talk = [m["content"] for m in fake.requests[1]["messages"] if m["role"] != "system"]
    assert talk == ["I am allergic to fish", "Noted.", "What did I say?"]


@pytest.fixture
def api(db):  # noqa: F811
    """The real routes; ``api.as_user`` is who is calling."""
    app = FastAPI()
    app.include_router(chat_routes.router)
    caller = dict(ME)
    app.dependency_overrides[chat_routes.get_db_connection] = lambda: db
    app.dependency_overrides[get_current_user] = lambda: caller
    client = TestClient(app)
    client.as_user = lambda user_id, role="user": caller.update(user_id=user_id, role=role)
    return client


def test_conversations_belong_to_one_person(db, token, model):  # noqa: F811
    model(says("Hi"), says("Hi"))
    mine = send(db, token, "  My   first\nquestion ", save=True).payload.conversation_id
    chat = ChatController()
    assert [c.title for c in chat.conversations(db, ME)] == ["My first question"]
    assert [m.content for m in chat.conversation(db, mine, ME).messages] == ["  My   first\nquestion ", "Hi"]

    for other in ({"user_id": "u2", "role": "user"}, {"user_id": "boss", "role": "admin"}):
        assert chat.conversations(db, other) == []
        assert chat.conversation(db, mine, other) is None
        assert chat.delete_conversation(db, mine, other) is False
        request = ChatRequest(messages=[{"role": "user", "content": "Hi"}], conversation_id=mine)
        assert asyncio.run(chat.send(db, request, other, token)).status_code == 404

    assert chat.delete_conversation(db, mine, ME) is True
    assert db.query(ChatMessageModel).count() == 0


def test_old_conversations_are_removed(db, monkeypatch):  # noqa: F811
    for age in (10, 100):
        key = chat_history.add_turn(db, "u1", None, f"{age} days", "ok", [])
        db.get(ChatConversationModel, key).updated_at = datetime.utcnow() - timedelta(days=age)
    db.commit()
    monkeypatch.setenv("CHAT_RETENTION_DAYS", "0")
    assert chat_history.purge(db) == 0
    monkeypatch.delenv("CHAT_RETENTION_DAYS")
    assert chat_history.purge(db) == 1
    assert [c.title for c in db.query(ChatConversationModel)] == ["10 days"]
    assert db.query(ChatMessageModel).count() == 2


def test_the_stream_route_sends_events(api, token, model, monkeypatch):
    async def events(self, db, request, current_user, authorization):
        assert request.messages[-1].content == "Hi" and authorization == token
        yield chat_controller._event("done", {"reply": "Hello"})

    monkeypatch.setattr(ChatController, "stream", events)
    response = api.post("/chat/stream", headers={"Authorization": token},
                        json={"messages": [{"role": "user", "content": "Hi"}]})
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == 'event: done\ndata: {"reply": "Hello"}\n\n'


# ── The question set ─────────────────────────────────────────────────────────

CASES = json.loads(eval_chat.CASES.read_text())
TOOLS = {t["function"]["name"]: t["function"]["parameters"]["properties"] for t in chat_tools.TOOL_DEFINITIONS}


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_every_question_expects_something_possible(case):
    assert set(case) <= {"id", "turns", "no_plan", "calls", "never", "args", "reply", "reply_not"}
    assert {"calls", "never", "reply", "reply_not"} & set(case)
    assert {*case.get("calls", []), *case.get("never", []), *case.get("args", {})} <= set(TOOLS)
    for tool, wanted in case.get("args", {}).items():
        for name, value in wanted.items():
            schema = TOOLS[tool][name]
            allowed = schema.get("enum") or schema.get("items", {}).get("enum")
            if allowed:
                assert set(value if isinstance(value, list) else [value]) <= set(allowed)


def test_the_runner_tells_right_from_wrong(model, monkeypatch):
    monkeypatch.setattr(chat_controller, "run_tool", chat_controller.run_tool)
    eval_chat.watch_tools()
    case = {"id": "x", "turns": ["Do I have rice?"], "calls": ["get_pantry"], "reply": "rice"}
    model(calls_tool("get_pantry"), says("Yes, rice."))
    problems, calls, _ = asyncio.run(eval_chat.run_case(case))
    assert problems == [] and calls == [("get_pantry", {})]
    model(says("No idea."))
    problems, _, _ = asyncio.run(eval_chat.run_case(case))
    assert problems == ["did not call get_pantry", "reply does not match /rice/"]
