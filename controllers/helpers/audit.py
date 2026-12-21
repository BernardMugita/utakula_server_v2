"""The audit log: every change to the catalogue, orders, costing and roles.

Changes are read off the database session rather than reported by each
controller. Foods and blends can be changed through the admin site and through
the app's older routes, and a route added later is covered without anyone
remembering to log it. Importing this module is what switches it on.

How it works: each flush, and each bulk delete, notes what changed. Just before
the commit the notes become rows, one per thing changed, in the same
transaction. Rolling back drops them.

Only changes made by a signed-in caller are recorded (utils.request_context), so
seed scripts and scheduled jobs write nothing here.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from sqlalchemy import event, inspect, select, update
from sqlalchemy.orm import Session

from models.audit_log_model import AuditLogModel
from models.blend_order_model import BlendOrderModel
from models.calorie_model import CalorieModel
from models.costing_model import CostingSettingModel, CostItemModel, IngredientCostModel
from models.delivery_holiday_model import DeliveryHolidayModel
from models.food_ingredient_model import FoodIngredientModel
from models.food_model import FoodModel
from models.membership_model import MembershipModel
from models.user_model import UserModel
from utils import request_context


class Action:
    CREATE = "create"
    UPDATE = "update"
    DELETE = "delete"
    VIEW = "view"
    EXPORT = "export"


FOOD = "food"
BLEND = "blend"  # a food whose role is blend; told apart when the row is written

# Model → (entity type, attribute that names it)
_TRACKED = {
    FoodModel: (FOOD, "name"),
    MembershipModel: ("membership", "membership_name"),
    CostItemModel: ("cost_item", "name"),
    CostingSettingModel: ("costing_setting", "key"),
    IngredientCostModel: ("ingredient_price", None),
    DeliveryHolidayModel: ("delivery_holiday", "name"),
    BlendOrderModel: ("blend_order", "blend_name"),
    UserModel: ("user", "username"),
}
# Customers place and pay for their own orders and edit their own accounts.
# Those are not administration, so only an admin's updates count.
_ADMIN_UPDATES_ONLY = (BlendOrderModel, UserModel)
# On a user only what an admin decides is of interest; the rest is personal.
_ONLY_FIELDS = {UserModel: {"role", "suspended_at", "suspended_reason"}}
_IGNORED = {"id", "created_at", "updated_at"}

_PENDING = "audit_pending"
_STORED = "audit_stored"


@dataclass
class _Change:
    action: str = Action.UPDATE
    label: Optional[str] = None
    is_blend: Optional[bool] = None
    food_id: Optional[str] = None  # an ingredient price is named after its food
    fields: Dict[str, dict] = field(default_factory=dict)
    # A recipe is compared line by line: {ingredient_id: {grams, optional}}
    lines_before: Dict[str, dict] = field(default_factory=dict)
    lines_after: Dict[str, dict] = field(default_factory=dict)

    def note(self, name: str, old: Any, new: Any) -> None:
        """Record a field, keeping the first old value if it changes twice."""
        if name in self.fields:
            self.fields[name]["to"] = new
        else:
            self.fields[name] = {"from": old, "to": new}


def _plain(value: Any) -> Any:
    """A value JSON can hold."""
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _actor() -> Optional[dict]:
    context = request_context.current()
    return context.claims if context else None


def _changes(session: Session) -> Dict[Tuple[str, str], _Change]:
    return session.info.setdefault(_PENDING, defaultdict(_Change))


@event.listens_for(Session, "before_flush")
def _read_unloaded(session: Session, _context, _instances) -> None:
    """Fetch old values the session never held.

    After a commit an object's values are dropped until next read. Setting one
    without reading it first leaves no trace of what it was, so it is read from
    the table here, before the update replaces it.
    """
    stored = session.info[_STORED] = {}
    if _actor() is None:
        return
    for obj in session.dirty:
        model = type(obj)
        if model not in _TRACKED and model not in (CalorieModel, FoodIngredientModel):
            continue
        state = inspect(obj)
        histories = [state.attrs[a.key].history for a in state.mapper.column_attrs]
        if any(h.added and not h.deleted for h in histories):
            key = state.mapper.primary_key[0]
            row = session.connection().execute(
                select(model.__table__).where(key == state.identity[0])
            ).mappings().first()
            if row is not None:
                stored[state] = {a.key: row[a.columns[0]] for a in state.mapper.column_attrs}


def _old_value(session: Session, state, name: str, history) -> Any:
    if history.deleted:
        return history.deleted[0]
    return session.info.get(_STORED, {}).get(state, {}).get(name)


def _values(session: Session, obj, action: str) -> Dict[str, Tuple[Any, Any]]:
    """{field: (old, new)} for the columns this flush wrote."""
    state = inspect(obj)
    result = {}
    for attribute in state.mapper.column_attrs:
        name = attribute.key
        if name in _IGNORED:
            continue
        if action == Action.UPDATE:
            history = state.attrs[name].history
            if history.added:
                old = _old_value(session, state, name, history)
                result[name] = (_plain(old), _plain(history.added[0]))
        else:
            value = _plain(state.dict.get(name))
            if value is not None:
                result[name] = (None, value) if action == Action.CREATE else (value, None)
    return result


def _line(values) -> dict:
    return {"grams": values["grams_per_reference"], "optional": bool(values["optional"])}


@event.listens_for(Session, "after_flush")
def _note_flush(session: Session, _context) -> None:
    actor = _actor()
    if actor is None:
        return
    for objects, action in (
        (session.new, Action.CREATE), (session.dirty, Action.UPDATE), (session.deleted, Action.DELETE),
    ):
        for obj in objects:
            _note_object(session, obj, action, actor)


def _note_object(session: Session, obj, action: str, actor: dict) -> None:
    model = type(obj)

    if model is CalorieModel:
        # Part of the food as far as an admin is concerned.
        for name, (old, new) in _values(session, obj, action).items():
            if name != "food_id" and obj.food_id:
                _changes(session)[(FOOD, obj.food_id)].note(f"calories_{name}", old, new)
        return

    if model is FoodIngredientModel:
        change = _changes(session)[(FOOD, obj.food_id)]
        line = _line({"grams_per_reference": obj.grams_per_reference, "optional": obj.optional})
        if action == Action.UPDATE:
            changed = _values(session, obj, action)
            old = {
                name: changed[name][0] if name in changed else getattr(obj, name)
                for name in ("grams_per_reference", "optional")
            }
            change.lines_before.setdefault(obj.ingredient_id, _line(old))
        if action != Action.DELETE:
            change.lines_after[obj.ingredient_id] = line
        elif change.lines_after.pop(obj.ingredient_id, None) is None:
            change.lines_before.setdefault(obj.ingredient_id, line)
        return

    if model not in _TRACKED:
        return
    if model in _ADMIN_UPDATES_ONLY and (action != Action.UPDATE or actor.get("role") != "admin"):
        return

    values = _values(session, obj, action)
    if model in _ONLY_FIELDS:
        values = {name: pair for name, pair in values.items() if name in _ONLY_FIELDS[model]}
    if not values:
        return

    entity_type, label = _TRACKED[model]
    entity_id = str(inspect(model).primary_key_from_instance(obj)[0])
    change = _changes(session)[(entity_type, entity_id)]
    if action != Action.UPDATE:
        change.action = action
    change.label = getattr(obj, label) if label else None
    if model is FoodModel:
        change.is_blend = obj.role == BLEND
    if model is IngredientCostModel:
        change.food_id = obj.food_id
    for name, (old, new) in values.items():
        change.note(name, old, new)


@event.listens_for(Session, "do_orm_execute")
def _note_bulk_delete(state) -> None:
    """query(...).delete() skips the flush, so read the rows before they go."""
    if not state.is_delete or _actor() is None:
        return
    model = state.bind_mapper.class_ if state.bind_mapper else None
    if model not in (FoodIngredientModel, CalorieModel):
        return
    query = select(model.__table__)
    if state.statement.whereclause is not None:
        query = query.where(state.statement.whereclause)
    for row in state.session.connection().execute(query).mappings():
        change = _changes(state.session)[(FOOD, row["food_id"])]
        if model is CalorieModel:
            change.note("calories_total", row["total"], None)
            change.note("calories_breakdown", _plain(row["breakdown"]), None)
        else:
            change.lines_before.setdefault(row["ingredient_id"], _line(row))


@event.listens_for(Session, "after_rollback")
def _forget(session: Session) -> None:
    session.info.pop(_PENDING, None)


@event.listens_for(Session, "before_commit")
def _write(session: Session) -> None:
    if _actor() is None or session.in_nested_transaction():
        return
    session.flush()  # so the last changes are noted too
    pending = session.info.pop(_PENDING, None)
    if not pending:
        return
    with session.no_autoflush:
        for (entity_type, entity_id), change in pending.items():
            _finish(session, entity_type, entity_id, change)


def _finish(session: Session, entity_type: str, entity_id: str, change: _Change) -> None:
    before = {k: v for k, v in change.lines_before.items() if change.lines_after.get(k) != v}
    after = {k: v for k, v in change.lines_after.items() if change.lines_before.get(k) != v}
    if before or after:
        names = dict(session.execute(
            select(FoodModel.id, FoodModel.name).where(FoodModel.id.in_(set(before) | set(after)))
        ).all())
        change.note("ingredients", *(
            sorted(({"ingredient_id": k, "name": names.get(k), **line} for k, line in lines.items()),
                   key=lambda line: line["name"] or "")
            for lines in (before, after)
        ))

    changes = {k: v for k, v in change.fields.items() if v["from"] != v["to"]}
    if not changes and change.action == Action.UPDATE:
        return  # saved without changing anything

    if entity_type == FOOD:
        if change.is_blend is None:
            row = session.execute(
                select(FoodModel.name, FoodModel.role).where(FoodModel.id == entity_id)
            ).first()
            if row is not None:
                change.label, change.is_blend = row.name, row.role == BLEND
        if change.is_blend:
            entity_type = BLEND
    elif change.food_id:
        change.label = session.scalar(select(FoodModel.name).where(FoodModel.id == change.food_id))

    session.add(_row(change.action, entity_type, entity_id, change.label, changes))


def _row(action: str, entity_type: str, entity_id: Optional[str], label: Optional[str],
         changes: dict) -> AuditLogModel:
    context = request_context.current()
    actor = context.claims
    name, role = actor.get("username"), actor.get("role")
    return AuditLogModel(
        actor_id=str(actor["user_id"]),
        actor_name=name[:50] if name else None,
        actor_role=role[:50] if role else None,
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        entity_label=label[:120] if label else None,
        changes=changes,
        ip_address=context.ip_address,
        user_agent=context.user_agent,
    )


def record(db: Session, action: str, entity_type: str, entity_id: Optional[str] = None,
           label: Optional[str] = None, details: Optional[dict] = None) -> None:
    """Log something that changes no data, such as opening a customer's profile."""
    if _actor() is None:
        return
    db.add(_row(action, entity_type, entity_id, label, _plain(details or {})))
    db.commit()


def forget_user(db: Session, user_id: str) -> None:
    """Take a departing person's details out of the log, keeping what was done.

    Does not commit: it belongs to the transaction that deletes the account.
    """
    # Why they were once suspended is about them too; that they were, stays.
    for row in db.scalars(
        select(AuditLogModel).where(AuditLogModel.entity_type == "user", AuditLogModel.entity_id == user_id)
    ):
        if "suspended_reason" in row.changes:
            row.changes = {k: v for k, v in row.changes.items() if k != "suspended_reason"}
    db.flush()
    options = {"synchronize_session": False}
    db.execute(
        update(AuditLogModel).where(AuditLogModel.actor_id == user_id)
        .values(actor_name=None, ip_address=None, user_agent=None), execution_options=options,
    )
    db.execute(
        update(AuditLogModel)
        .where(AuditLogModel.entity_type == "user", AuditLogModel.entity_id == user_id)
        .values(entity_label=None), execution_options=options,
    )
