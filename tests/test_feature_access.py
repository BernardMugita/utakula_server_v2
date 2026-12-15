"""Who reaches the paid features, and how far.

Plus carries the pantry and shopping list; Elite carries those plus Athlete-0
and preparation instructions. A trial unlocks its own tier. A lapsed subscriber
keeps reads and loses writes.
"""

import asyncio
import importlib
import importlib.util
import sys
import types
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

from controllers.helpers import chat_tools, feature_access
from controllers.helpers.chat_tools import ToolContext, ToolOutcome, run_tool
from controllers.helpers.feature_access import (
    ELITE_FEATURES,
    PLUS_FEATURES,
    Access,
    Feature,
    access_summary,
    access_to,
    is_allowed,
)
from utils.enums import SubscriptionStatus

PLUS_FLAGS = {"pantry": True, "shopping_list": True, "shared_meal_plans": True, "no_ads": True}
ELITE_FLAGS = {
    **PLUS_FLAGS,
    "athlete_zero": True,
    "preparation_instructions": True,
    "family_meal_plans": True,
}


def subscription(flags, status=SubscriptionStatus.ACTIVE, ends_in_days=10):
    return types.SimpleNamespace(
        membership=types.SimpleNamespace(features=flags),
        subscription_status=status,
        subscription_end_date=datetime.utcnow() + timedelta(days=ends_in_days),
    )


# ---------------------------------------------------------------------------
# The rules
# ---------------------------------------------------------------------------


def test_no_subscription_reaches_nothing():
    assert set(access_summary(None).values()) == {"none"}


@pytest.mark.parametrize("feature", list(Feature))
def test_plus_trial_unlocks_plus_only(feature):
    sub = subscription(PLUS_FLAGS, SubscriptionStatus.TRIAL)
    expected = Access.FULL if feature in PLUS_FEATURES else Access.NONE
    assert access_to(sub, feature) == expected


@pytest.mark.parametrize("feature", list(Feature))
def test_elite_trial_unlocks_everything(feature):
    assert access_to(subscription(ELITE_FLAGS, SubscriptionStatus.TRIAL), feature) == Access.FULL


@pytest.mark.parametrize(
    "status,ends_in_days,expected",
    [
        (SubscriptionStatus.ACTIVE, 10, Access.FULL),
        (SubscriptionStatus.GRACE_PERIOD, 3, Access.FULL),
        (SubscriptionStatus.CANCELLED, 5, Access.FULL),  # still inside the paid period
        (SubscriptionStatus.CANCELLED, -1, Access.READ_ONLY),
        (SubscriptionStatus.EXPIRED, -1, Access.READ_ONLY),
    ],
)
def test_lapsing_drops_to_read_only(status, ends_in_days, expected):
    sub = subscription(ELITE_FLAGS, status, ends_in_days)
    assert access_to(sub, Feature.ATHLETE_ZERO) == expected


def test_lapsed_plus_never_gains_read_access_to_elite_features():
    sub = subscription(PLUS_FLAGS, SubscriptionStatus.EXPIRED, -1)
    assert access_to(sub, Feature.ATHLETE_ZERO) == Access.NONE


def test_only_a_true_flag_grants():
    """A truthy-looking value written by hand is not a grant."""
    sub = subscription({"pantry": "yes", "athlete_zero": 1})
    assert access_to(sub, Feature.PANTRY) == Access.NONE
    assert access_to(sub, Feature.ATHLETE_ZERO) == Access.NONE


@pytest.mark.parametrize(
    "access,write,allowed",
    [
        (Access.FULL, True, True),
        (Access.FULL, False, True),
        (Access.READ_ONLY, False, True),
        (Access.READ_ONLY, True, False),
        (Access.NONE, False, False),
        (Access.NONE, True, False),
    ],
)
def test_reads_survive_lapse_writes_do_not(access, write, allowed):
    assert is_allowed(access, write) is allowed


def test_locked_error_names_the_tier_to_buy():
    exc = feature_access.feature_locked(Feature.ATHLETE_ZERO, Access.NONE)
    assert exc.status_code == 402
    assert exc.detail["code"] == "feature_locked"
    assert exc.detail["required_tier"] == "elite"
    assert feature_access.required_tier(Feature.PANTRY) == "plus"


def _migration(suffix):
    path = next(Path("alembic/versions").glob(f"*_{suffix}.py"))
    spec = importlib.util.spec_from_file_location(suffix, path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def test_migrations_grant_what_the_code_expects():
    """The migrations inline their flag lists; together they must match the code."""
    gates = _migration("membership_feature_gates")
    sharing = _migration("meal_plan_sharing_gates")

    def flags(new):
        return {key for key, value in new.items() if value is True}

    assert set(gates.PLUS) | flags(sharing.NEW["PLUS"]) == {f.value for f in PLUS_FEATURES}
    assert set(gates.ELITE) | flags(sharing.NEW["ELITE"]) == {f.value for f in ELITE_FEATURES}
    assert gates._flags_for("ELITE_ANNUALY") == gates.ELITE
    assert gates._flags_for("PLUS_MONTHLY") == gates.PLUS
    assert sharing._tier("ELITE_ANNUALY") == "ELITE"
    assert sharing.NEW["PLUS"]["max_shared_users"] == feature_access.PLUS_MAX_SHARED_USERS
    assert sharing.NEW["ELITE"]["max_shared_users"] == feature_access.ELITE_MAX_SHARED_USERS


def test_family_plans_are_elite_and_sharing_is_plus():
    assert feature_access.required_tier(Feature.FAMILY_MEAL_PLAN) == "elite"
    assert feature_access.required_tier(Feature.SHARED_MEAL_PLAN) == "plus"


@pytest.mark.parametrize("flags, expected", [
    ({"shared_meal_plans": True, "max_shared_users": 1}, 1),
    ({"shared_meal_plans": True, "max_shared_users": 6}, 6),
    # A limit without the flag shares with nobody.
    ({"max_shared_users": 6}, 0),
    ({"shared_meal_plans": True, "max_shared_users": "lots"}, 0),
])
def test_share_limit_comes_from_the_membership(flags, expected):
    assert feature_access.max_shared_users(subscription(flags)) == expected


def test_lapsed_owner_keeps_their_limit():
    """Read-only, not reset: the number decides whether they are over it."""
    sub = subscription({"shared_meal_plans": True, "max_shared_users": 6},
                       SubscriptionStatus.EXPIRED, -1)
    assert feature_access.max_shared_users(sub) == 6
    assert feature_access.max_shared_users(None) == 0


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@pytest.fixture
def stub_connect(monkeypatch):
    """``connect`` dials the database on import; hand out a dummy session instead."""
    module = types.ModuleType("connect")
    module.SessionLocal = lambda: types.SimpleNamespace(close=lambda: None)
    monkeypatch.setitem(sys.modules, "connect", module)
    return module


def _gates(router_module):
    module = importlib.import_module(router_module)
    gates = {}
    for route in module.router.routes:
        for dep in route.dependant.dependencies:
            if hasattr(dep.call, "feature"):
                gates[route.path] = (dep.call.feature, dep.call.write)
    return module, gates


def test_pantry_routes_are_gated(stub_connect):
    _, gates = _gates("routes.pantry_routes")
    assert gates == {
        "/pantry/list": (Feature.PANTRY, False),
        "/pantry/add": (Feature.PANTRY, True),
        "/pantry/remove": (Feature.PANTRY, True),
        "/pantry/seed_from_history": (Feature.PANTRY, True),
    }


def test_athlete_routes_are_gated_and_admin_routes_are_not(stub_connect):
    module, gates = _gates("routes.athlete_routes")
    assert gates == {
        "/athlete/profile/get": (Feature.ATHLETE_ZERO, False),
        "/athlete/profile/save": (Feature.ATHLETE_ZERO, True),
        "/athlete/blends/catalogue": (Feature.ATHLETE_ZERO, False),
        "/athlete/blends/prescribe": (Feature.ATHLETE_ZERO, True),
        "/athlete/log/add": (Feature.ATHLETE_ZERO, True),
        "/athlete/log/list": (Feature.ATHLETE_ZERO, False),
        "/athlete/orders/quote": (Feature.ATHLETE_ZERO, True),
        "/athlete/orders/checkout": (Feature.ATHLETE_ZERO, True),
        "/athlete/orders/get": (Feature.ATHLETE_ZERO, False),
        "/athlete/orders/list": (Feature.ATHLETE_ZERO, False),
        "/athlete/streak/get": (Feature.ATHLETE_ZERO, False),
    }
    admin_paths = {r.path for r in module.router.routes if "/admin/" in r.path}
    assert admin_paths and admin_paths.isdisjoint(gates)


def test_dependency_raises_402_on_a_write_while_lapsed(stub_connect, monkeypatch):
    from utils.auth_dependency import require_feature

    monkeypatch.setattr(feature_access, "access_for", lambda db, uid, f, role=None: Access.READ_ONLY)
    user = {"user_id": "u1"}

    read = require_feature(Feature.ATHLETE_ZERO, write=False)
    assert asyncio.run(read(current_user=user)) is user

    write = require_feature(Feature.ATHLETE_ZERO)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(write(current_user=user))
    assert caught.value.status_code == 402
    assert caught.value.detail["access"] == "read_only"


# ---------------------------------------------------------------------------
# Chat tools
# ---------------------------------------------------------------------------


@pytest.fixture
def ctx():
    return ToolContext(db=None, current_user={"user_id": "u1"}, authorization="Bearer t")


def _spy(monkeypatch, name):
    calls = []

    async def fake(ctx, **kwargs):
        calls.append(kwargs)
        return ToolOutcome(result={"ok": True}, summary="ran")

    monkeypatch.setitem(chat_tools.TOOL_DISPATCH, name, fake)
    return calls


def test_plus_user_cannot_get_preparation_instructions(ctx, monkeypatch):
    calls = _spy(monkeypatch, "get_preparation_instructions")
    monkeypatch.setattr(chat_tools, "access_for", lambda db, uid, f: Access.NONE)

    outcome = asyncio.run(run_tool("get_preparation_instructions", {"foods": ["ugali"]}, ctx))

    assert calls == []
    assert outcome.ok is False
    assert outcome.result["locked"] is True
    assert "Elite" in outcome.result["message"]


def test_lapsed_user_can_read_but_not_change_the_pantry(ctx, monkeypatch):
    reads = _spy(monkeypatch, "get_pantry")
    writes = _spy(monkeypatch, "add_pantry_items")
    monkeypatch.setattr(chat_tools, "access_for", lambda db, uid, f: Access.READ_ONLY)

    assert asyncio.run(run_tool("get_pantry", {}, ctx)).ok is True
    outcome = asyncio.run(run_tool("add_pantry_items", {"items": []}, ctx))

    assert len(reads) == 1 and writes == []
    assert outcome.result["locked"] is True


def test_free_tools_never_check_the_tier(ctx, monkeypatch):
    _spy(monkeypatch, "get_user_metrics")

    def explode(*args):
        raise AssertionError("a free tool looked up the tier")

    monkeypatch.setattr(chat_tools, "access_for", explode)
    assert asyncio.run(run_tool("get_user_metrics", {}, ctx)).ok is True


def test_every_gated_tool_exists():
    assert set(chat_tools.TOOL_FEATURES) <= set(chat_tools.TOOL_DISPATCH)


def test_locked_outcome_names_the_feature_for_the_app(ctx, monkeypatch):
    _spy(monkeypatch, "get_preparation_instructions")
    monkeypatch.setattr(chat_tools, "access_for", lambda db, uid, f: Access.NONE)

    outcome = asyncio.run(run_tool("get_preparation_instructions", {"foods": ["ugali"]}, ctx))

    assert outcome.locked_feature == "preparation_instructions"


# ---------------------------------------------------------------------------
# Admins
# ---------------------------------------------------------------------------


def test_admin_reaches_everything_without_a_subscription():
    assert set(access_summary(None, role="admin").values()) == {"full"}
    assert set(access_summary(None, role="user").values()) == {"none"}
    # No database needed: the role decides before any lookup.
    assert feature_access.access_for(None, "u1", Feature.ATHLETE_ZERO, role="admin") == Access.FULL


def test_admin_passes_the_route_gate_without_a_database(monkeypatch):
    from utils.auth_dependency import require_feature

    def no_db():
        raise AssertionError("an admin request opened a session")

    module = types.ModuleType("connect")
    module.SessionLocal = no_db
    monkeypatch.setitem(sys.modules, "connect", module)

    admin = {"user_id": "a1", "role": "admin"}
    gate = require_feature(Feature.PREPARATION_INSTRUCTIONS)
    assert asyncio.run(gate(current_user=admin)) is admin


def test_admin_can_use_locked_chat_tools(monkeypatch):
    calls = _spy(monkeypatch, "get_preparation_instructions")
    monkeypatch.setattr(chat_tools, "access_for", lambda db, uid, f: Access.NONE)
    admin_ctx = ToolContext(db=None, current_user={"user_id": "a1", "role": "admin"}, authorization="Bearer t")

    outcome = asyncio.run(run_tool("get_preparation_instructions", {"foods": ["ugali"]}, admin_ctx))

    assert outcome.ok is True and len(calls) == 1
