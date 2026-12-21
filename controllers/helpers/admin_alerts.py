"""Finding what an admin should know about, without them having to look.

``sweep`` runs every few minutes (main.py) over what the server already records:
sign-ins, the audit log, payments, assistant usage and the API's errors. Reading the records,
rather than raising alerts where things happen, keeps this out of the way of
signing in and paying.

Two sorts of check:

* A run: the same thing several times in a short while. While it goes on, its
  alert is updated rather than repeated. Once dealt with, or quiet for a day,
  only new occurrences count towards another.
* A single event, such as someone being made an admin. Reported once.

New alerts are also emailed to ADMIN_ALERT_EMAILS, if set.
"""

import html
import logging
import os
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Dict, List, Optional

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from controllers.helpers.api_health import BUCKET_MINUTES
from controllers.helpers.auth_events import PASSWORD, AuthEvent, retention_days
from controllers.helpers.billing import UNDERPAID_PATTERN
from models.admin_alert_model import AdminAlertModel
from models.ai_usage_model import AiUsageModel
from models.api_health_model import ApiErrorModel, ApiStatModel
from models.audit_log_model import AuditLogModel
from models.auth_event_model import AuthEventModel
from models.payment_history_model import PaymentHistoryModel
from models.user_model import UserModel
from utils.enums import PaymentStatus

logger = logging.getLogger(__name__)

URGENT, WARNING = "urgent", "warning"

SWEEP_MINUTES = 5
# An alert nothing has been added to for this long is over.
QUIET = timedelta(hours=24)

# Longer than it looks: a run can straddle two sweeps.
SIGN_IN_WINDOW = timedelta(minutes=20)
ACCOUNT_FAILURES = 5
# One address can be many customers behind the same mobile network.
ADDRESS_FAILURES = 20
# The most the server accepts for one account in 15 minutes (utils.rate_limit).
RESET_FAILURES = 5

PAYMENT_WINDOW = timedelta(hours=1)
PAYMENT_FAILURES = 5
PAYMENT_PEOPLE = 3  # one customer trying over and over is not an outage
# M-PESA answers within a minute or two, whether paid, cancelled or ignored.
NO_ANSWER_AFTER = timedelta(hours=1)

ASSISTANT_WINDOW = timedelta(minutes=30)
ASSISTANT_FAILURES = 5

API_WINDOW = timedelta(minutes=20)
# Either many errors overall, or one route that is mostly failing.
API_ERRORS, API_SHARE = 10, 0.1
ROUTE_ERRORS, ROUTE_SHARE = 5, 0.5

# How far back single events are looked for, in case the server was down.
LOOK_BACK = timedelta(days=2)


@dataclass
class Finding:
    kind: str
    key: str
    severity: str
    title: str
    body: str
    first_seen_at: datetime
    last_seen_at: datetime
    times: int = 1
    user_id: Optional[str] = None
    details: dict = field(default_factory=dict)


def _latest(db: Session, key: str) -> Optional[AdminAlertModel]:
    return db.scalars(
        select(AdminAlertModel).where(AdminAlertModel.key == key).order_by(AdminAlertModel.id.desc()).limit(1)
    ).first()


def _ongoing(alert: Optional[AdminAlertModel], now: datetime) -> bool:
    return alert is not None and alert.resolved_at is None and alert.last_seen_at >= now - QUIET


def _run(db: Session, now: datetime, key: str, seen: List[datetime], threshold: int, count) -> Optional[dict]:
    """The dates and count of a run, or None if there isn't one worth an alert.

    ``seen`` holds the times inside the window; ``count`` is a query for all of
    them, used to keep the total of a run that has outlasted the window.
    """
    if not seen:
        return None
    latest = _latest(db, key)
    if _ongoing(latest, now):
        first = latest.first_seen_at
        return {"first_seen_at": first, "last_seen_at": max(latest.last_seen_at, *seen),
                "times": db.scalar(count(first)) or len(seen)}
    if latest is not None:
        # What was already looked at does not count towards a new alert.
        seen = [at for at in seen if at > (latest.resolved_at or latest.last_seen_at)]
    if len(seen) < threshold:
        return None
    return {"first_seen_at": min(seen), "last_seen_at": max(seen), "times": len(seen)}


def _people(db: Session, user_ids) -> Dict[str, UserModel]:
    ids = [i for i in set(user_ids) if i]
    return {u.id: u for u in db.scalars(select(UserModel).where(UserModel.id.in_(ids)))} if ids else {}


# ── Sign-ins ──

def _account_run(db: Session, now: datetime, kind: str, threshold: int, *criteria):
    """(user, run) for each account with a run of these events."""
    seen: Dict[str, List[datetime]] = defaultdict(list)
    for user_id, at in db.execute(
        select(AuthEventModel.user_id, AuthEventModel.created_at).where(
            AuthEventModel.user_id.is_not(None), AuthEventModel.created_at >= now - SIGN_IN_WINDOW, *criteria)
    ):
        seen[user_id].append(at)
    users = _people(db, seen)
    for user_id, times in seen.items():
        def count(since, user_id=user_id):
            return select(func.count()).select_from(AuthEventModel).where(
                AuthEventModel.user_id == user_id, AuthEventModel.created_at >= since, *criteria)

        run = _run(db, now, f"{kind}:{user_id}", times, threshold, count)
        if run and user_id in users:
            yield users[user_id], run


def failed_logins(db: Session, now: datetime) -> List[Finding]:
    """Many wrong passwords for one account."""
    findings = []
    for user, run in _account_run(
        db, now, "failed_logins", ACCOUNT_FAILURES,
        AuthEventModel.event == AuthEvent.LOGIN_FAILED, AuthEventModel.reason == "wrong_password",
    ):
        admin = user.role == "admin"
        got_in = db.scalar(select(func.count()).select_from(AuthEventModel).where(
            AuthEventModel.user_id == user.id, AuthEventModel.event == AuthEvent.LOGIN,
            AuthEventModel.method == PASSWORD, AuthEventModel.created_at >= run["last_seen_at"],
        ))
        findings.append(Finding(
            "failed_logins", f"failed_logins:{user.id}", URGENT if admin else WARNING,
            f"Repeated wrong passwords for {'the admin ' if admin else ''}{user.username}",
            ("Someone then signed in with the right password. Usually that is the owner remembering it; "
             "if the sign-ins come from somewhere unexpected, suspend the account.")
            if got_in else
            "The right password did not follow in the next few minutes. It may be the owner, or someone guessing.",
            user_id=user.id, **run,
        ))
    return findings


def guessed_resets(db: Session, now: datetime) -> List[Finding]:
    """Many wrong password-reset codes for one account."""
    return [
        Finding(
            "reset_failures", f"reset_failures:{user.id}", URGENT if user.role == "admin" else WARNING,
            f"Repeated wrong reset codes for {user.username}",
            "Someone is trying to reset this password without the right emailed code. "
            "Further tries are blocked for a few minutes at a time.",
            user_id=user.id, **run,
        )
        for user, run in _account_run(
            db, now, "reset_failures", RESET_FAILURES, AuthEventModel.event == AuthEvent.RESET_FAILED)
    ]


def one_address(db: Session, now: datetime) -> List[Finding]:
    """Many failed sign-ins from one address, whichever accounts they were for."""
    seen: Dict[str, List[datetime]] = defaultdict(list)
    accounts: Dict[str, set] = defaultdict(set)
    for ip, user_id, at in db.execute(
        select(AuthEventModel.ip_address, AuthEventModel.user_id, AuthEventModel.created_at).where(
            AuthEventModel.event == AuthEvent.LOGIN_FAILED, AuthEventModel.ip_address.is_not(None),
            AuthEventModel.created_at >= now - SIGN_IN_WINDOW)
    ):
        seen[ip].append(at)
        accounts[ip].add(user_id)
    findings = []
    for ip, times in seen.items():
        def count(since, ip=ip):
            return select(func.count()).select_from(AuthEventModel).where(
                AuthEventModel.event == AuthEvent.LOGIN_FAILED, AuthEventModel.ip_address == ip,
                AuthEventModel.created_at >= since)

        run = _run(db, now, f"address:{ip}", times, ADDRESS_FAILURES, count)
        if run:
            known = len(accounts[ip] - {None})
            tried = f"{known} known account{'' if known == 1 else 's'}" if known else "no known account"
            findings.append(Finding(
                "address", f"address:{ip}", WARNING, f"Many failed sign-ins from {ip}",
                f"The latest were for {tried}{' and some unknown names' if known and None in accounts[ip] else ''}. "
                "One address can be many customers on the same mobile network.",
                details={"ip_address": ip}, **run,
            ))
    return findings


# ── Admins ──

def role_changes(db: Session, now: datetime) -> List[Finding]:
    """Someone was made an admin, or stopped being one."""
    findings = []
    rows = db.scalars(select(AuditLogModel).where(
        AuditLogModel.entity_type == "user", AuditLogModel.action == "update",
        AuditLogModel.created_at >= now - LOOK_BACK)).all()
    users = _people(db, [r.entity_id for r in rows])
    for row in rows:
        role = (row.changes or {}).get("role")
        user = users.get(row.entity_id)
        if not role or user is None or _latest(db, f"role:{row.id}"):
            continue
        made = role.get("to") == "admin"
        findings.append(Finding(
            "role_change", f"role:{row.id}", URGENT if made else WARNING,
            f"{user.username} {'was made an admin' if made else 'is no longer an admin'}",
            "If you didn't expect this, change it back on their page, then check what the admin who did it "
            "has been doing.",
            row.created_at, row.created_at, user_id=user.id,
            # Named when read, so that it goes if they delete their account.
            details={"actor_id": row.actor_id},
        ))
    return findings


# ── Payments ──

def underpaid(db: Session, now: datetime) -> List[Finding]:
    """Money arrived, but too little, so the customer was given nothing."""
    payments = db.scalars(select(PaymentHistoryModel).where(
        PaymentHistoryModel.payment_status == PaymentStatus.FAILED,
        PaymentHistoryModel.failure_reason.like(UNDERPAID_PATTERN),
        PaymentHistoryModel.created_at >= now - LOOK_BACK)).all()
    users = _people(db, [p.user_id for p in payments])
    return [
        Finding(
            "underpaid", f"underpaid:{p.id}", URGENT, f"{users[p.user_id].username} paid the wrong amount",
            f"{p.failure_reason}. They were given nothing for it, so refund them or sort it out by hand.",
            p.created_at, p.created_at, user_id=p.user_id, details={"payment_id": p.id},
        )
        for p in payments if p.user_id in users and not _latest(db, f"underpaid:{p.id}")
    ]


def no_answer(db: Session, now: datetime) -> List[Finding]:
    """M-PESA was asked and never said what happened, so someone may have paid for nothing."""
    waiting = PaymentHistoryModel.payment_status == PaymentStatus.PENDING

    # Settled since: nothing left to do.
    for alert in db.scalars(select(AdminAlertModel).where(
        AdminAlertModel.kind == "no_answer", AdminAlertModel.resolved_at.is_(None))
    ):
        if not db.scalar(select(PaymentHistoryModel.id).where(
                waiting, PaymentHistoryModel.id == alert.details.get("payment_id"))):
            alert.resolved_at = now

    payments = db.scalars(select(PaymentHistoryModel).where(
        waiting, PaymentHistoryModel.provider_request_id.is_not(None),
        PaymentHistoryModel.created_at >= now - LOOK_BACK,
        PaymentHistoryModel.created_at <= now - NO_ANSWER_AFTER)).all()
    users = _people(db, [p.user_id for p in payments])
    return [
        Finding(
            "no_answer", f"no_answer:{p.id}", WARNING,
            f"No answer from M-PESA about {users[p.user_id].username}'s payment",
            f"{p.currency} {float(p.amount):,.0f} is still waiting. Check the M-PESA statement: "
            "if it was paid, they haven't been given what they bought.",
            p.created_at, p.created_at, user_id=p.user_id, details={"payment_id": p.id},
        )
        for p in payments if p.user_id in users and not _latest(db, f"no_answer:{p.id}")
    ]


def payments_failing(db: Session, now: datetime) -> List[Finding]:
    """Most payments failing at once, for several people."""
    rows = db.execute(select(
        PaymentHistoryModel.user_id, PaymentHistoryModel.payment_status, PaymentHistoryModel.created_at,
    ).where(
        PaymentHistoryModel.created_at >= now - PAYMENT_WINDOW,
        PaymentHistoryModel.payment_status.in_([PaymentStatus.FAILED, PaymentStatus.COMPLETED]),
    )).all()
    failed = [r for r in rows if r.payment_status == PaymentStatus.FAILED]
    if len(failed) * 2 <= len(rows) or len({r.user_id for r in failed}) < PAYMENT_PEOPLE:
        return []

    def count(since):
        return select(func.count()).select_from(PaymentHistoryModel).where(
            PaymentHistoryModel.payment_status == PaymentStatus.FAILED, PaymentHistoryModel.created_at >= since)

    run = _run(db, now, "payments_failing", [r.created_at for r in failed], PAYMENT_FAILURES, count)
    return [Finding(
        "payments_failing", "payments_failing", URGENT, "Most payments are failing",
        f"{len(failed)} of the last {len(rows)} payments, all within an hour, did not go through. "
        "Customers do cancel, but this many points at M-PESA or its settings.",
        **run,
    )] if run else []


# ── Assistant ──

def assistant_failing(db: Session, now: datetime) -> List[Finding]:
    rows = db.execute(
        select(AiUsageModel.ok, AiUsageModel.created_at).where(AiUsageModel.created_at >= now - ASSISTANT_WINDOW)
    ).all()
    failed = [r.created_at for r in rows if not r.ok]
    if len(failed) * 2 <= len(rows):
        return []

    def count(since):
        return select(func.count()).select_from(AiUsageModel).where(
            AiUsageModel.ok.is_(False), AiUsageModel.created_at >= since)

    run = _run(db, now, "assistant_failing", failed, ASSISTANT_FAILURES, count)
    return [Finding(
        "assistant_failing", "assistant_failing", URGENT, "The assistant is failing",
        f"{len(failed)} of the last {len(rows)} messages, all within half an hour, ended in an error. "
        "Check the AI provider's status and your limits there.",
        **run,
    )] if run else []


# ── The API ──

def api_errors(db: Session, now: datetime) -> List[Finding]:
    """The server failing: often overall, or nearly always on one route."""
    since = now - API_WINDOW
    errors = db.execute(select(
        ApiErrorModel.method, ApiErrorModel.route, ApiErrorModel.created_at,
    ).where(ApiErrorModel.created_at >= since)).all()
    if len(errors) < ROUTE_ERRORS:
        return []
    # Counted in stretches of ten minutes, so this can start a little earlier.
    requests = {
        (method, route): int(count) for method, route, count in db.execute(
            select(ApiStatModel.method, ApiStatModel.route, func.sum(ApiStatModel.requests))
            .where(ApiStatModel.starts_at > since - timedelta(minutes=BUCKET_MINUTES))
            .group_by(ApiStatModel.method, ApiStatModel.route))
    }
    by_route = Counter((e.method, e.route) for e in errors)
    failing = [
        name for name, count in by_route.most_common()
        if count >= ROUTE_ERRORS and count >= ROUTE_SHARE * requests.get(name, 0)
    ]
    total = sum(requests.values())
    widespread = len(errors) >= API_ERRORS and len(errors) >= API_SHARE * total
    if not failing and not widespread:
        return []

    def count(first):
        return select(func.count()).select_from(ApiErrorModel).where(ApiErrorModel.created_at >= first)

    run = _run(db, now, "api_errors", [e.created_at for e in errors], ROUTE_ERRORS, count)
    if not run:
        return []
    worst = ", ".join(f"{method} {route} ({n})" for (method, route), n in by_route.most_common(3))
    return [Finding(
        "api_errors", "api_errors", URGENT, "The server is returning errors",
        f"{len(errors)} of about {max(total, len(errors))} requests failed in 20 minutes. "
        f"Mostly: {worst}."[:500], **run,
    )]


CHECKS: List[Callable[[Session, datetime], List[Finding]]] = [
    failed_logins, guessed_resets, one_address, role_changes,
    underpaid, no_answer, payments_failing, assistant_failing, api_errors,
]


# ── Running them ──

def _save(db: Session, finding: Finding, now: datetime) -> Optional[AdminAlertModel]:
    """Add or update the alert; returned only if it is new."""
    values = vars(finding)
    latest = _latest(db, finding.key)
    if _ongoing(latest, now):
        for name, value in values.items():
            setattr(latest, name, value)
        return None
    alert = AdminAlertModel(**values)
    db.add(alert)
    return alert


def sweep(db: Session, now: Optional[datetime] = None) -> List[AdminAlertModel]:
    """Run every check, save what they find, and return the alerts that are new."""
    now = now or datetime.utcnow()
    new: List[AdminAlertModel] = []
    for check in CHECKS:
        # Each on its own, so that one breaking does not silence the rest.
        try:
            added = [alert for finding in check(db, now) if (alert := _save(db, finding, now))]
            db.commit()
            new.extend(added)
        except Exception:
            db.rollback()
            logger.exception("Alert check %s failed", check.__name__)
    return new


def recipients() -> List[str]:
    return [e.strip() for e in os.getenv("ADMIN_ALERT_EMAILS", "").split(",") if e.strip()]


def email(alerts: List[AdminAlertModel]) -> None:
    """One message for everything new in this sweep."""
    to = recipients()
    if not alerts or not to:
        return
    from services.email_services import EmailService

    ordered = sorted(alerts, key=lambda a: a.severity != URGENT)
    subject = ordered[0].title if len(ordered) == 1 else f"{len(ordered)} new alerts"
    footer = "See Alerts on the Utakula admin site for the details."
    text = "\n\n".join(f"{a.title}\n{a.body}" for a in ordered) + f"\n\n{footer}"
    page = "".join(f"<p><strong>{html.escape(a.title)}</strong><br>{html.escape(a.body)}</p>" for a in ordered)
    service = EmailService()
    for address in to:
        service._send_email(address, f"Utakula alert: {subject}",
                            f"<html><body>{page}<p>{footer}</p></body></html>", text)


def purge(db: Session, now: Optional[datetime] = None) -> int:
    """Kept as long as the sign-in history, because some of these hold addresses too."""
    days = retention_days()
    if days <= 0:
        return 0
    cutoff = (now or datetime.utcnow()) - timedelta(days=days)
    removed = db.execute(delete(AdminAlertModel).where(AdminAlertModel.last_seen_at < cutoff)).rowcount
    db.commit()
    return removed


def _job(work: Callable[[Session], object], what: str) -> None:
    from connect import SessionLocal

    db = SessionLocal()
    try:
        work(db)
    except Exception:
        db.rollback()
        logger.exception("Could not %s", what)
    finally:
        db.close()


def sweep_job() -> None:
    _job(lambda db: email(sweep(db)), "check for alerts")


def purge_job() -> None:
    _job(purge, "remove old alerts")
