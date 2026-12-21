"""The admin site's view of how the API is doing."""

import time
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from controllers.helpers import api_health
from controllers.helpers.blend_delivery import to_local
from models.api_health_model import ApiErrorModel, ApiStatModel
from schemas.admin_schema import ApiErrorRow, ApiHealthPoint, ApiHealthSummary, ApiRouteRow, ApiTotals

RECENT_ERRORS = 50
DAYS = {"week": 7, "month": 30}


def _add(totals: ApiTotals, row) -> None:
    totals.requests += row.requests
    totals.errors += row.errors
    totals.refused += row.refused
    totals.slow += row.slow
    totals.total_ms += row.total_ms
    totals.max_ms = max(totals.max_ms, row.max_ms)


class AdminHealthController:

    def summary(self, db: Session, period: str = "day", now: Optional[datetime] = None) -> ApiHealthSummary:
        """``period``: day is the last 24 hours, by the hour; week and month go by Nairobi days."""
        now = now or datetime.utcnow()
        began = time.perf_counter()
        db.execute(text("SELECT 1"))
        database_ms = (time.perf_counter() - began) * 1000

        offset = to_local(now).utcoffset() or timedelta(0)
        if period == "day":
            step = timedelta(hours=1)
            latest = now.replace(minute=0, second=0, microsecond=0)
            count = 24
        else:
            step = timedelta(days=1)
            # Midnight in Nairobi, in UTC as everything is stored.
            latest = (now + offset).replace(hour=0, minute=0, second=0, microsecond=0) - offset
            count = DAYS[period]
        since = latest - step * (count - 1)

        recorded_since = db.scalar(select(func.min(ApiStatModel.starts_at)))
        totals = ApiTotals()
        points = [
            ApiHealthPoint(
                start=since + step * i,
                recorded=recorded_since is not None and since + step * (i + 1) > recorded_since,
            ) for i in range(count)
        ]
        routes: Dict[Tuple[str, str], ApiTotals] = defaultdict(ApiTotals)
        for row in db.execute(
            select(
                ApiStatModel.starts_at, ApiStatModel.method, ApiStatModel.route, ApiStatModel.requests,
                ApiStatModel.errors, ApiStatModel.refused, ApiStatModel.slow, ApiStatModel.total_ms,
                ApiStatModel.max_ms,
            ).where(ApiStatModel.starts_at >= since)
        ):
            index = (row.starts_at - since) // step
            if index >= count:
                continue  # saved while this was being read, just past the hour
            for group in (totals, points[index], routes[(row.method, row.route)]):
                _add(group, row)

        return ApiHealthSummary(
            period=period,
            started_at=api_health.started_at,
            database_ms=round(database_ms, 1),
            recorded_since=recorded_since,
            totals=totals,
            points=points,
            routes=[
                ApiRouteRow(method=method, route=route, **group.model_dump())
                for (method, route), group in sorted(
                    routes.items(), key=lambda item: (-item[1].errors, -item[1].requests, item[0]))
            ],
            errors=[
                ApiErrorRow.model_validate(e, from_attributes=True) for e in db.scalars(
                    select(ApiErrorModel).where(ApiErrorModel.created_at >= since)
                    .order_by(ApiErrorModel.id.desc()).limit(RECENT_ERRORS))
            ],
        )
