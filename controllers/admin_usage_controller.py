"""How many people use Utakula, and whether they come back.

Built on ``user_activity_days``, one row per person per day in Nairobi. Nothing
is known from before the first of those rows, so anything reaching further back
is given as None: unknown is not the same as nobody.

Admins are left out, since running the admin site would count as using the app.
A deleted account takes its days with it, so past figures can fall a little.
"""

from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from controllers.helpers.blend_delivery import to_local
from models.user_activity_day_model import UserActivityDayModel
from models.user_model import UserModel
from schemas.admin_schema import ActiveWindow, RetentionCohort, UsageDay, UsageSummary

# Sign-up weeks in the retention table, and how many later weeks each is followed
# for. The first of those is the second week: days 7 to 13 after signing up.
COHORTS = 12
WEEKS_FOLLOWED = 7

NOT_ADMIN = UserModel.role != "admin"


def _rolling(active: Dict[str, List[date]], width: int) -> Counter:
    """For each day, how many people were active in the ``width`` days ending on it.

    Takes each person's days in order. Being active on a day counts for that day
    and the ``width - 1`` after it; where two such stretches overlap, the person
    still counts once.
    """
    people: Counter = Counter()
    for days in active.values():
        counted_to = date.min
        for day in days:
            end = day + timedelta(days=width - 1)
            current = max(day, counted_to + timedelta(days=1))
            while current <= end:
                people[current] += 1
                current += timedelta(days=1)
            counted_to = end
    return people


class AdminUsageController:

    def summary(self, db: Session, days: int = 30, now: Optional[datetime] = None) -> UsageSummary:
        local = to_local(now or datetime.utcnow())
        today = local.date()
        first = today - timedelta(days=days - 1)
        this_week = today - timedelta(days=today.weekday())
        oldest_cohort = this_week - timedelta(weeks=COHORTS)
        # Far enough for the 30 days ending on the first day shown, for the 30
        # days before the latest 30, and for the oldest cohort.
        since = min(first - timedelta(days=29), today - timedelta(days=59), oldest_cohort)

        active: Dict[str, List[date]] = defaultdict(list)
        for user_id, day in db.execute(
            select(UserActivityDayModel.user_id, UserActivityDayModel.day)
            .join(UserModel, UserModel.id == UserActivityDayModel.user_id)
            .where(NOT_ADMIN, UserActivityDayModel.day >= since, UserActivityDayModel.day <= today)
            .order_by(UserActivityDayModel.user_id, UserActivityDayModel.day)
        ):
            active[user_id].append(day)

        # Anyone's, admins included: it is when recording began, not who was seen.
        recorded_from = db.scalar(select(func.min(UserActivityDayModel.day)))

        # Stored in UTC, so the local midnight is converted back for the query.
        since_utc = datetime.combine(since, datetime.min.time()) - (local.utcoffset() or timedelta(0))
        joined: Dict[str, date] = {
            user_id: to_local(created_at).date()
            for user_id, created_at in db.execute(
                select(UserModel.id, UserModel.created_at).where(NOT_ADMIN, UserModel.created_at >= since_utc)
            )
        }
        signups = Counter(joined.values())
        dated_from = self._signups_dated_from(db)

        windows = {width: _rolling(active, width) for width in (1, 7, 30)}

        def active_in(width: int, day: date) -> Optional[int]:
            if recorded_from is None or day - timedelta(days=width - 1) < recorded_from:
                return None
            return windows[width][day]

        def latest(width: int) -> ActiveWindow:
            return ActiveWindow(
                people=windows[width][today],
                previous=active_in(width, today - timedelta(days=width)),
                complete=active_in(width, today) is not None,
            )

        shown = [first + timedelta(days=i) for i in range(days)]
        return UsageSummary(
            days=days,
            recorded_from=recorded_from,
            total_users=db.scalar(select(func.count()).select_from(UserModel).where(NOT_ADMIN)) or 0,
            today=latest(1),
            last_7=latest(7),
            last_30=latest(30),
            signups=sum(signups[day] for day in shown),
            by_day=[
                UsageDay(
                    day=day,
                    active=active_in(1, day),
                    active_7=active_in(7, day),
                    active_30=active_in(30, day),
                    signups=None if dated_from and day < dated_from else signups[day],
                )
                for day in shown
            ],
            cohorts=self._cohorts(joined, active, oldest_cohort, today, recorded_from),
        )

    def _signups_dated_from(self, db: Session) -> Optional[date]:
        """The first day sign-ups are known for, or None if every account has a date.

        Accounts from before dates were kept have none, so earlier days did have
        sign-ups; it is not known how many.
        """
        if not db.scalar(select(func.count()).where(UserModel.created_at.is_(None))):
            return None
        earliest = db.scalar(select(func.min(UserModel.created_at)))
        return to_local(earliest).date() if earliest else date.max

    def _cohorts(self, joined: Dict[str, date], active: Dict[str, List[date]], oldest: date,
                 today: date, recorded_from: Optional[date]) -> List[RetentionCohort]:
        """People grouped by the week they signed up, newest first."""
        members: Dict[date, List[str]] = defaultdict(list)
        for user_id, day in joined.items():
            members[day - timedelta(days=day.weekday())].append(user_id)

        # Weeks are counted from each person's own sign-up day, so that joining
        # on a Sunday does not make Monday their second week.
        weeks_seen = {
            user_id: {(day - joined[user_id]).days // 7 for day in days}
            for user_id, days in active.items() if user_id in joined
        }

        def came_back(start: date, week: int) -> Optional[int]:
            opens = start + timedelta(weeks=week)
            # A week lasts six more days, and whoever joined on the Sunday starts six days later.
            closes = opens + timedelta(days=12)
            if recorded_from is None or opens < recorded_from or closes >= today:
                return None
            return sum(week in weeks_seen.get(user_id, ()) for user_id in members[start])

        return [
            RetentionCohort(
                week_start=start,
                signups=len(members[start]),
                came_back=[came_back(start, week) for week in range(1, WEEKS_FOLLOWED + 1)],
            )
            for start in (oldest + timedelta(weeks=i) for i in reversed(range(COHORTS)))
        ]
