"""How much the assistant is used, across everyone.

Counts only: no message is kept (models.ai_usage_model). Tokens are what the
provider charges by, but prices are not stored here, so no cost is given.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, Optional, Set

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from controllers.account_controller import model_name
from controllers.helpers.blend_delivery import to_local
from models.ai_usage_model import AiUsageModel
from models.user_model import UserModel
from schemas.admin_schema import (
    AiTotals,
    AiUsageDay,
    AiUsageModelRow,
    AiUsageSummary,
    AiUsageUser,
)

TOP_USERS = 20


def _add(totals: AiTotals, row) -> None:
    totals.turns += 1
    totals.prompt_tokens += row.prompt_tokens
    totals.completion_tokens += row.completion_tokens
    totals.requests += row.requests
    totals.recipes += row.recipe_requests
    totals.actions += row.actions
    totals.failed += not row.ok


def _tokens(totals: AiTotals) -> int:
    return totals.prompt_tokens + totals.completion_tokens


class AdminAiController:

    def summary(self, db: Session, days: int = 30, now: Optional[datetime] = None) -> AiUsageSummary:
        local = to_local(now or datetime.utcnow())
        first = (local - timedelta(days=days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        # Stored in UTC, so the local midnight is converted back for the query.
        since = first.replace(tzinfo=None) - (local.utcoffset() or timedelta(0))

        totals = AiTotals()
        by_day = {
            day: AiUsageDay(day=day)
            for day in ((first + timedelta(days=i)).date() for i in range(days))
        }
        by_model: Dict[str, AiTotals] = defaultdict(AiTotals)
        by_user: Dict[str, AiTotals] = defaultdict(AiTotals)
        last_used: Dict[str, datetime] = {}
        users_on: Dict[object, Set[str]] = defaultdict(set)

        for row in db.execute(
            select(
                AiUsageModel.user_id, AiUsageModel.model, AiUsageModel.created_at,
                AiUsageModel.requests, AiUsageModel.recipe_requests, AiUsageModel.prompt_tokens,
                AiUsageModel.completion_tokens, AiUsageModel.actions, AiUsageModel.ok,
            ).where(AiUsageModel.created_at >= since)
        ):
            day = to_local(row.created_at).date()
            if day not in by_day:
                continue  # written while this was being read, just past midnight
            for group in (totals, by_day[day], by_model[row.model], by_user[row.user_id]):
                _add(group, row)
            users_on[day].add(row.user_id)
            last_used[row.user_id] = max(last_used.get(row.user_id, row.created_at), row.created_at)

        for day, people in users_on.items():
            by_day[day].users = len(people)

        top = sorted(by_user.items(), key=lambda item: (-_tokens(item[1]), item[0]))[:TOP_USERS]
        names = dict(db.execute(
            select(UserModel.id, UserModel.username).where(UserModel.id.in_([user_id for user_id, _ in top]))
        ).all())

        return AiUsageSummary(
            days=days,
            totals=totals,
            users=len(by_user),
            recorded_since=db.scalar(select(func.min(AiUsageModel.created_at))),
            by_day=list(by_day.values()),
            by_model=[
                AiUsageModelRow(model=model, name=model_name(model), **group.model_dump())
                for model, group in sorted(by_model.items(), key=lambda item: -_tokens(item[1]))
            ],
            top_users=[
                AiUsageUser(user_id=user_id, username=names.get(user_id, "Unknown"),
                            last_used_at=last_used[user_id], **group.model_dump())
                for user_id, group in top
            ],
        )
