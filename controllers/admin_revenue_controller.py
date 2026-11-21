"""Revenue, subscriptions and renewals for the admin site.

Where the numbers come from:

* **Revenue** is completed payments, nothing else. A subscription row is
  overwritten on every renewal (controllers.helpers.billing), so it cannot be
  summed; the payment ledger is the record of money in.
* **New / renewal / plan change** is read off each user's sequence of
  completed subscription payments: the first is new, a later one for the same
  membership as the one before it is a renewal, any other is a plan change.
* **Monthly recurring revenue** is what active paid subscriptions are worth per
  month: each membership's price spread over its billing cycle. Trials and
  plans that will not renew (cancelled, or renewal switched off) are excluded.
* **Due to renew** is a live subscription whose period ends inside the window.
  Nothing charges a customer automatically — M-PESA needs them to approve the
  prompt — so "expected" means expected if they renew, not money in hand.

Months are bucketed in the app's local time, the same offset deliveries use.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from controllers.helpers.blend_delivery import to_local
from controllers.helpers.costing import Costing
from models.blend_order_model import BlendOrderModel
from models.membership_model import MembershipModel
from models.payment_history_model import PaymentHistoryModel
from models.subscription_model import SubscriptionModel
from models.user_model import UserModel
from schemas.admin_schema import (
    MonthRevenue,
    PaymentRow,
    PlanRevenue,
    RevenueSummary,
    RevenueTotals,
    SubscriptionRow,
)
from utils.enums import BillingCycle, PaymentStatus, SubscriptionStatus

CYCLE_MONTHS = {BillingCycle.MONTHLY: 1, BillingCycle.QUARTERLY: 3, BillingCycle.ANNUAL: 12}
LIVE = (SubscriptionStatus.TRIAL, SubscriptionStatus.ACTIVE, SubscriptionStatus.GRACE_PERIOD,
        SubscriptionStatus.CANCELLED)


def _value(enum_or_str) -> Optional[str]:
    return None if enum_or_str is None else getattr(enum_or_str, "value", enum_or_str)


def _when(payment: PaymentHistoryModel) -> datetime:
    return payment.payment_date or payment.created_at


def _month_key(moment: datetime) -> str:
    return to_local(moment).strftime("%Y-%m")


def _months_back(now: datetime, count: int) -> List[str]:
    local = to_local(now)
    year, month = local.year, local.month
    keys = []
    for _ in range(count):
        keys.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    return list(reversed(keys))


def _monthly_price(membership: Optional[MembershipModel]) -> float:
    if membership is None:
        return 0.0
    return float(membership.membership_price or 0) / CYCLE_MONTHS.get(membership.billing_cycle, 1)


def _is_kit(payment: PaymentHistoryModel) -> bool:
    """A payment for blend kits — one kit, or a cart of them — rather than a plan."""
    return bool(payment.blend_order_id or payment.basket_id)


def _kits_for(db: Session, payments: List[PaymentHistoryModel]) -> Dict[str, List[BlendOrderModel]]:
    """payment id → the kits it paid for."""
    single = {p.blend_order_id: p.id for p in payments if p.blend_order_id}
    baskets = {p.basket_id: p.id for p in payments if p.basket_id}
    found: Dict[str, List[BlendOrderModel]] = defaultdict(list)
    if single:
        for order in db.scalars(select(BlendOrderModel).where(BlendOrderModel.id.in_(list(single)))):
            found[single[order.id]].append(order)
    if baskets:
        for order in db.scalars(select(BlendOrderModel).where(BlendOrderModel.basket_id.in_(list(baskets)))):
            found[baskets[order.basket_id]].append(order)
    return found


def _kit_label(kits: List[BlendOrderModel]) -> Optional[str]:
    """"Nguvu", or "3 kits: Nguvu, Kiini"."""
    if not kits:
        return None
    names = list(dict.fromkeys(k.blend_name for k in kits))
    return names[0] if len(kits) == 1 else f"{len(kits)} kits: {', '.join(names)}"


def _renews(sub: SubscriptionModel) -> bool:
    """Whether this subscription is expected to be paid for again."""
    return sub.subscription_status in (SubscriptionStatus.ACTIVE, SubscriptionStatus.GRACE_PERIOD) and bool(sub.auto_renew)


def _outlook(sub: SubscriptionModel) -> str:
    status = sub.subscription_status
    if status == SubscriptionStatus.TRIAL:
        return "trial ends"
    if status == SubscriptionStatus.GRACE_PERIOD:
        return "in grace period"
    if status == SubscriptionStatus.CANCELLED or not sub.auto_renew:
        return "won't renew"
    return "due to renew"


class AdminRevenueController:

    def _classify(self, payments: List[PaymentHistoryModel]) -> Dict[str, str]:
        """payment id → new | renewal | plan change, for subscription payments."""
        by_user: Dict[str, List[PaymentHistoryModel]] = defaultdict(list)
        for p in payments:
            if not _is_kit(p):
                by_user[p.user_id].append(p)
        kinds = {}
        for rows in by_user.values():
            previous = None
            for p in sorted(rows, key=_when):
                if previous is None:
                    kinds[p.id] = "new"
                elif str(p.membership_id) == str(previous.membership_id):
                    kinds[p.id] = "renewal"
                else:
                    kinds[p.id] = "plan change"
                previous = p
        return kinds

    def _subscriptions(self, db: Session) -> List[SubscriptionModel]:
        """Each user's current subscription row (the latest, as billing reads it)."""
        latest: Dict[str, SubscriptionModel] = {}
        for sub in db.scalars(select(SubscriptionModel).order_by(SubscriptionModel.created_at)):
            latest[sub.user_id] = sub
        return list(latest.values())

    def _subscription_row(self, sub: SubscriptionModel, users, memberships, paid: Dict[str, list],
                          now: datetime) -> SubscriptionRow:
        user = users.get(sub.user_id)
        membership = memberships.get(sub.membership_id)
        end = sub.subscription_end_date
        payments = paid.get(sub.user_id, [])
        return SubscriptionRow(
            user_id=sub.user_id,
            username=user.username if user else None,
            email=user.email if user else None,
            plan=membership.membership_name if membership else None,
            billing_cycle=_value(membership.billing_cycle) if membership else None,
            price=float(membership.membership_price) if membership else 0.0,
            status=_value(sub.subscription_status),
            outlook=_outlook(sub),
            auto_renew=bool(sub.auto_renew),
            start_date=sub.subscription_start_date,
            end_date=end,
            days_left=(end - now).days if end else None,
            payments=len(payments),
            lifetime_value=round(sum(float(p.amount or 0) for p in payments), 2),
        )

    def summary(self, db: Session, months: int = 12, window_days: int = 30,
                now: Optional[datetime] = None) -> RevenueSummary:
        now = now or datetime.utcnow()
        memberships = {m.id: m for m in db.scalars(select(MembershipModel))}
        users = {u.id: u for u in db.scalars(select(UserModel))}
        completed = list(db.scalars(
            select(PaymentHistoryModel).where(PaymentHistoryModel.payment_status == PaymentStatus.COMPLETED)
        ))
        kinds = self._classify(completed)
        paid_subs_by_user: Dict[str, list] = defaultdict(list)
        for p in completed:
            if not _is_kit(p):
                paid_subs_by_user[p.user_id].append(p)

        # Kits are costed at the prices in force when each was paid for.
        kits_by_payment = _kits_for(db, [p for p in completed if _is_kit(p)])
        costing = Costing(db, history=True) if kits_by_payment else None

        # ── Totals and months ──
        keys = _months_back(now, months)
        series = {k: MonthRevenue(month=k) for k in keys}
        this_month, last_month = keys[-1], keys[-2] if len(keys) > 1 else None
        totals = RevenueTotals()
        plan_revenue: Dict[str, float] = defaultdict(float)
        for p in completed:
            amount = float(p.amount or 0)
            key = _month_key(_when(p))
            is_blend = _is_kit(p)
            kits = kits_by_payment.get(p.id, [])
            totals.all_time += amount
            kit_cost = 0.0
            if is_blend:
                totals.blend_kits += amount
                kit_cost = sum(costing.order(order).total for order in kits)
                totals.kit_costs += kit_cost
                totals.kit_profit += amount - kit_cost
            else:
                totals.subscriptions += amount
                plan_revenue[p.membership_id] += amount
            if key == this_month:
                totals.this_month += amount
            elif key == last_month:
                totals.last_month += amount
            bucket = series.get(key)
            if bucket is None:
                continue
            if is_blend:
                bucket.blend_kits += amount
                bucket.kit_orders += max(1, len(kits))
                bucket.kit_costs += kit_cost
                bucket.kit_profit += amount - kit_cost
            else:
                bucket.subscriptions += amount
                kind = kinds.get(p.id)
                if kind == "new":
                    bucket.new_subscriptions += 1
                elif kind == "renewal":
                    bucket.renewals += 1
                else:
                    bucket.plan_changes += 1
            bucket.total += amount

        # ── Subscriptions now ──
        subs = self._subscriptions(db)
        live_paid = [
            s for s in subs
            if s.subscription_status in (SubscriptionStatus.ACTIVE, SubscriptionStatus.GRACE_PERIOD,
                                         SubscriptionStatus.CANCELLED)
            and s.subscription_end_date and s.subscription_end_date > now
        ]
        mrr = sum(_monthly_price(memberships.get(s.membership_id)) for s in live_paid if _renews(s))

        status_counts: Dict[str, int] = defaultdict(int)
        for s in subs:
            status_counts[_value(s.subscription_status)] += 1

        horizon = now + timedelta(days=window_days)
        upcoming = sorted(
            (s for s in subs
             if s.subscription_status in LIVE and s.subscription_end_date
             and now <= s.subscription_end_date <= horizon),
            key=lambda s: s.subscription_end_date,
        )
        lapsed = sorted(
            (s for s in subs
             if s.subscription_end_date and now - timedelta(days=window_days) <= s.subscription_end_date < now
             and s.subscription_status in (SubscriptionStatus.EXPIRED, SubscriptionStatus.CANCELLED,
                                           SubscriptionStatus.TRIAL)),
            key=lambda s: s.subscription_end_date,
            reverse=True,
        )
        expected = sum(
            float(memberships[s.membership_id].membership_price)
            for s in upcoming if _renews(s) and s.membership_id in memberships
        )

        trialled = {s.user_id for s in subs if s.trial_used or s.trial_start_date}
        converted = {uid for uid in trialled if paid_subs_by_user.get(uid)}

        active_by_plan: Dict[str, int] = defaultdict(int)
        for s in live_paid:
            active_by_plan[s.membership_id] += 1
        plans = [
            PlanRevenue(
                membership_id=m.id,
                name=m.membership_name,
                billing_cycle=_value(m.billing_cycle),
                price=float(m.membership_price),
                is_active=bool(m.is_active),
                active_subscribers=active_by_plan.get(m.id, 0),
                revenue=round(plan_revenue.get(m.id, 0.0), 2),
            )
            for m in sorted(memberships.values(), key=lambda m: float(m.membership_price))
        ]

        failed = list(db.scalars(
            select(PaymentHistoryModel).where(
                PaymentHistoryModel.payment_status == PaymentStatus.FAILED,
                PaymentHistoryModel.created_at >= now - timedelta(days=window_days),
            )
        ))

        row = lambda s: self._subscription_row(s, users, memberships, paid_subs_by_user, now)  # noqa: E731
        return RevenueSummary(
            currency="KES",
            totals=RevenueTotals(**{k: round(v, 2) for k, v in totals.model_dump().items()}),
            months=[
                m.model_copy(update={"subscriptions": round(m.subscriptions, 2),
                                     "blend_kits": round(m.blend_kits, 2), "total": round(m.total, 2),
                                     "kit_costs": round(m.kit_costs, 2), "kit_profit": round(m.kit_profit, 2)})
                for m in series.values()
            ],
            mrr=round(mrr, 2),
            paying_subscribers=sum(1 for s in live_paid if s.subscription_status != SubscriptionStatus.CANCELLED),
            subscription_status=[{"label": k, "count": v} for k, v in sorted(status_counts.items(), key=lambda kv: -kv[1])],
            window_days=window_days,
            upcoming=[row(s) for s in upcoming],
            expected_renewal_revenue=round(expected, 2),
            lapsed=[row(s) for s in lapsed],
            trials_started=len(trialled),
            trials_converted=len(converted),
            plans=plans,
            failed_payments=len(failed),
            failed_amount=round(sum(float(p.amount or 0) for p in failed), 2),
        )

    def payments(self, db: Session, kind: Optional[str] = None, status: Optional[str] = None,
                 limit: int = 200) -> List[PaymentRow]:
        query = select(PaymentHistoryModel).order_by(PaymentHistoryModel.created_at.desc()).limit(limit)
        if kind == "subscription":
            query = query.where(PaymentHistoryModel.blend_order_id.is_(None),
                                PaymentHistoryModel.basket_id.is_(None))
        elif kind == "blend kit":
            query = query.where(or_(PaymentHistoryModel.blend_order_id.is_not(None),
                                    PaymentHistoryModel.basket_id.is_not(None)))
        if status:
            query = query.where(PaymentHistoryModel.payment_status == PaymentStatus(status))
        rows = list(db.scalars(query))

        users = {u.id: u for u in db.scalars(select(UserModel).where(UserModel.id.in_({r.user_id for r in rows})))} if rows else {}
        memberships = {m.id: m for m in db.scalars(select(MembershipModel))}
        kits_by_payment = _kits_for(db, [r for r in rows if _is_kit(r)])
        # Classify against every completed payment, not just this page of them.
        kinds = self._classify(list(db.scalars(
            select(PaymentHistoryModel).where(PaymentHistoryModel.payment_status == PaymentStatus.COMPLETED)
        )))

        result = []
        for p in rows:
            user = users.get(p.user_id)
            is_blend = _is_kit(p)
            membership = memberships.get(p.membership_id)
            result.append(PaymentRow(
                id=p.id,
                date=_when(p),
                user_id=p.user_id,
                username=user.username if user else None,
                kind="blend kit" if is_blend else "subscription",
                item=_kit_label(kits_by_payment.get(p.id, [])) if is_blend else (membership.membership_name if membership else None),
                type=None if is_blend else kinds.get(p.id),
                amount=float(p.amount or 0),
                currency=p.currency or "KES",
                status=_value(p.payment_status),
                method=_value(p.payment_method),
                reference=p.payment_reference,
                failure_reason=p.failure_reason,
            ))
        return result

    def subscriptions(self, db: Session, status: Optional[str] = None,
                      now: Optional[datetime] = None) -> List[SubscriptionRow]:
        now = now or datetime.utcnow()
        subs = self._subscriptions(db)
        if status:
            subs = [s for s in subs if _value(s.subscription_status) == status]
        users = {u.id: u for u in db.scalars(select(UserModel))}
        memberships = {m.id: m for m in db.scalars(select(MembershipModel))}
        paid: Dict[str, list] = defaultdict(list)
        for p in db.scalars(select(PaymentHistoryModel).where(
            PaymentHistoryModel.payment_status == PaymentStatus.COMPLETED,
            PaymentHistoryModel.blend_order_id.is_(None),
            PaymentHistoryModel.basket_id.is_(None),
        )):
            paid[p.user_id].append(p)
        rows = [self._subscription_row(s, users, memberships, paid, now) for s in subs]
        far = datetime.max
        return sorted(rows, key=lambda r: r.end_date or far)
