"""Assistant usage: counted per turn, shown on the user dashboard.

The model is faked; what is under test is what gets counted and how the
dashboard adds it up.
"""

import asyncio
import types
from datetime import datetime, timedelta

import pytest
from groq import RateLimitError
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from controllers import chat_controller
from controllers.account_controller import AccountController, model_name
from controllers.chat_controller import ChatController
from controllers.helpers import ai_usage, chat_preparation
from models.ai_usage_model import AiUsageModel
from models.membership_model import MembershipModel
from models.models import Base
from models.subscription_model import SubscriptionModel
from models.user_model import UserModel
from schemas.chat_schema import ChatRequest
from tests.test_account import OTHER, USER, plans, subscribe  # noqa: F401  fixtures

account = AccountController()


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")

    @event.listens_for(engine, "before_cursor_execute", retval=True)
    def _sqlite_ddl(conn, cursor, statement, parameters, context, executemany):
        return statement.replace(" ON UPDATE CURRENT_TIMESTAMP", ""), parameters

    Base.metadata.create_all(bind=engine, tables=[
        UserModel.__table__, MembershipModel.__table__, SubscriptionModel.__table__, AiUsageModel.__table__,
    ])
    session = sessionmaker(bind=engine)()
    session.add_all([
        UserModel(id=USER["user_id"], username="ann", email="ann@x.ke"),
        UserModel(id=OTHER["user_id"], username="ben", email="ben@x.ke"),
    ])
    session.commit()
    try:
        yield session
    finally:
        session.close()


def reply(content="Done.", tool_calls=None, prompt=100, completion=20):
    return types.SimpleNamespace(
        choices=[types.SimpleNamespace(message=types.SimpleNamespace(content=content, tool_calls=tool_calls))],
        usage=types.SimpleNamespace(prompt_tokens=prompt, completion_tokens=completion),
    )


def tool_call(name, arguments="{}"):
    return types.SimpleNamespace(id=f"call_{name}", function=types.SimpleNamespace(name=name, arguments=arguments))


class FakeModel:
    """Answers each create() with the next scripted response."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.chat = types.SimpleNamespace(completions=types.SimpleNamespace(create=self.create))

    async def create(self, **kwargs):
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def ask(db, monkeypatch, model, user=USER):
    monkeypatch.setattr(chat_controller, "get_client", lambda: model)
    monkeypatch.setattr(chat_preparation, "get_client", lambda: model)
    request = ChatRequest(messages=[{"role": "user", "content": "How do I cook pilau?"}])
    return asyncio.run(ChatController().send(db, request, user, "Bearer x"))


def test_a_turn_is_one_row_with_every_call_summed(db, monkeypatch):
    async def fake_tool(name, arguments, ctx):
        # The recipe tool calls the smaller model from inside the turn.
        await chat_preparation.write_preparation_instructions(["Pilau"])
        return types.SimpleNamespace(result={"ok": True}, summary="Wrote a recipe", ok=True,
                                     locked_feature=None, pantry=None, meal_plan=None, pending_change=None)

    monkeypatch.setattr(chat_controller, "run_tool", fake_tool)
    model = FakeModel(
        reply(content="", tool_calls=[tool_call("get_preparation_instructions")], prompt=900, completion=40),
        reply(content="## Pilau", prompt=300, completion=500),   # the recipe model
        reply(content="Here's how.", prompt=1400, completion=120),
    )
    out = ask(db, monkeypatch, model)
    assert out.status == "success"

    row = db.query(AiUsageModel).one()
    assert (row.requests, row.recipe_requests, row.actions, row.ok) == (2, 1, 1, True)
    assert (row.prompt_tokens, row.completion_tokens) == (2600, 660)
    assert row.model == chat_controller.CHAT_MODEL


def test_a_failed_turn_is_recorded_as_failed(db, monkeypatch):
    error = RateLimitError("slow down", response=types.SimpleNamespace(
        request=None, status_code=429, headers={}), body=None)
    out = ask(db, monkeypatch, FakeModel(error))
    assert out.status_code == 429
    # Nothing reached the model's answer, so nothing is counted.
    assert db.query(AiUsageModel).count() == 0

    model = FakeModel(reply(content="", tool_calls=[tool_call("x")]), error)

    async def fake_tool(name, arguments, ctx):
        return types.SimpleNamespace(result={}, summary="", ok=True, locked_feature=None, pantry=None, meal_plan=None, pending_change=None)

    monkeypatch.setattr(chat_controller, "run_tool", fake_tool)
    ask(db, monkeypatch, model)
    row = db.query(AiUsageModel).one()
    assert row.ok is False and row.requests == 1


def test_a_call_outside_a_turn_counts_nothing():
    ai_usage._current.set(None)
    ai_usage.count(reply())  # no meter: no error, nothing recorded


def test_dashboard_adds_up_this_month_and_the_last_30_days(db, plans):
    now = datetime.utcnow()
    for days_ago, ok in ((0, True), (0, True), (1, False), (2, True), (45, True), (400, True)):
        db.add(AiUsageModel(user_id=USER["user_id"], model="openai/gpt-oss-120b", requests=2,
                            recipe_requests=1 if days_ago == 0 else 0, prompt_tokens=1000,
                            completion_tokens=100, actions=1, ok=ok,
                            created_at=now - timedelta(days=days_ago)))
    db.add(AiUsageModel(user_id=OTHER["user_id"], model="m", requests=9, recipe_requests=0,
                        prompt_tokens=9, completion_tokens=9, actions=0, ok=True, created_at=now))
    db.commit()

    view = account.ai(db, USER)
    assert view.all_time.turns == 6 and view.all_time.failed == 1 and view.all_time.tokens == 6600
    assert view.all_time.recipes == 2
    assert len(view.days) == 30 and view.days[-1].turns == 2
    assert sum(d.turns for d in view.days) == 4  # 45 and 400 days ago fall outside
    # The month split depends on today's date; together they never include old rows.
    assert view.this_month.turns + view.last_month.turns <= 5
    assert view.this_month.turns >= 2
    assert view.last_used_at is not None and view.first_used_at < view.last_used_at

    assert [m.id for m in view.models] == [chat_controller.CHAT_MODEL, chat_preparation.PREP_MODEL]
    assert all(m.name and m.provider.endswith("served by Groq") or m.provider == "Served by Groq" for m in view.models)
    caps = {c.key: c.access for c in view.capabilities}
    assert caps == {"meal_plans": "full", "pantry": "none", "preparation_instructions": "none"}


def test_capabilities_follow_the_plan(db, plans):
    subscribe(db, plans.elite)
    caps = {c.key: (c.access, c.required_tier) for c in account.ai(db, USER).capabilities}
    assert caps["pantry"] == ("full", "plus")
    assert caps["preparation_instructions"] == ("full", "elite")


def test_someone_new(db):
    view = account.ai(db, USER)
    assert view.all_time.turns == 0 and view.last_used_at is None
    assert all(d.turns == 0 for d in view.days)


def test_model_names_read_like_products():
    assert model_name("openai/gpt-oss-120b") == "GPT-OSS 120B"
    assert model_name("moonshotai/kimi-k2-instruct") == "Kimi K2 Instruct"
    assert model_name("llama-3.3-70b-versatile") == "Llama 3.3 70B Versatile"
