"""Paying for a tier, end to end, with Daraja stubbed out.

Runs the real controllers against an in-memory database. The stubs stand in for
Safaricom only — what a payment grants, when, and how many times is all the
code under test.
"""

import asyncio
import json
import types
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from controllers.helpers import billing
from controllers.helpers.billing import renewal_window
from controllers.helpers.feature_access import access_summary
from controllers.payment_controller import PaymentController
from controllers.subscription_controller import SubscriptionController
from models.alert_model import AlertModel
from models.membership_model import MembershipModel
from models.models import Base
from models.payment_history_model import PaymentHistoryModel
from models.subscription_model import SubscriptionModel
from models.user_model import UserModel
from schemas.membership_schema import MembershipRead
from schemas.payment_schema import CheckoutRequest, PaymentGet, PaymentRead
from schemas.subscription_schema import StartTrialRequest, SubscriptionCancel, SubscriptionRead
from utils import mpesa_client
from utils.enums import BillingCycle, MembershipType, PaymentStatus, SubscriptionStatus

TOKEN = "callback-secret"
USER = {"user_id": "11111111-1111-4111-8111-111111111111"}
OTHER = {"user_id": "22222222-2222-4222-8222-222222222222"}


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def db():
    engine = create_engine("sqlite+pysqlite:///:memory:")
    Base.metadata.create_all(
        bind=engine,
        tables=[
            UserModel.__table__,
            MembershipModel.__table__,
            SubscriptionModel.__table__,
            PaymentHistoryModel.__table__,
            AlertModel.__table__,
        ],
    )
    session = sessionmaker(bind=engine)()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def plans(db):
    plus = MembershipModel(
        membership_type=MembershipType.PLUS, membership_name="Utakula Plus",
        membership_price=600, billing_cycle=BillingCycle.MONTHLY,
        features={"pantry": True, "shopping_list": True,
                  "shared_meal_plans": True, "max_shared_users": 1},
    )
    elite = MembershipModel(
        membership_type=MembershipType.ELITE, membership_name="Utakula Elite",
        membership_price=800, billing_cycle=BillingCycle.MONTHLY,
        features={"pantry": True, "shopping_list": True,
                  "athlete_zero": True, "preparation_instructions": True,
                  "shared_meal_plans": True, "max_shared_users": 6, "family_meal_plans": True},
    )
    db.add_all([plus, elite])
    db.commit()
    return types.SimpleNamespace(plus=plus, elite=elite)


class FakeDaraja:
    """Records pushes and answers queries the way a test tells it to."""

    def __init__(self):
        self.pushes = []
        self.query_result = mpesa_client.StkQueryResult(result_code=None, result_desc="pending")
        self.push_error = None
        self._n = 0

    async def stk_push(self, **kwargs):
        if self.push_error:
            raise self.push_error
        self._n += 1
        self.pushes.append(kwargs)
        return mpesa_client.StkPushResult(
            checkout_request_id=f"ws_CO_{self._n}",
            merchant_request_id=f"m-{self._n}",
            customer_message="Check your phone",
        )

    async def stk_query(self, checkout_request_id, config=None):
        return self.query_result


@pytest.fixture
def daraja(monkeypatch):
    fake = FakeDaraja()
    monkeypatch.setattr(mpesa_client, "stk_push", fake.stk_push)
    monkeypatch.setattr(mpesa_client, "stk_query", fake.stk_query)
    monkeypatch.setattr(
        mpesa_client, "load_config",
        lambda: types.SimpleNamespace(callback_token=TOKEN),
    )
    return fake


payments = PaymentController()
subscriptions = SubscriptionController()


def checkout(db, membership, user=USER, phone="0712 345 678"):
    return asyncio.run(payments.checkout(
        CheckoutRequest(membership_id=membership.id, phone_number=phone), db, user
    ))


def body_of(response):
    if hasattr(response, "body"):
        return response.status_code, json.loads(response.body)
    return 200, response.model_dump(mode="json")


def callback(checkout_id, *, code=0, amount=800, receipt="SGR7XYZ123"):
    stk = {
        "MerchantRequestID": "m", "CheckoutRequestID": checkout_id,
        "ResultCode": code, "ResultDesc": "ok" if code == 0 else "Request cancelled by user",
    }
    if code == 0:
        stk["CallbackMetadata"] = {"Item": [
            {"Name": "Amount", "Value": amount},
            {"Name": "MpesaReceiptNumber", "Value": receipt},
            {"Name": "TransactionDate", "Value": 20261004120000},
            {"Name": "PhoneNumber", "Value": 254712345678},
        ]}
    return {"Body": {"stkCallback": stk}}


def only_payment(db):
    return db.query(PaymentHistoryModel).one()


def status_of(db, user=USER):
    return subscriptions.check_subscription_status(db, user)



# ---------------------------------------------------------------------------
# Phone numbers and callback parsing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("raw", [
    "0712345678", "0712 345 678", "+254712345678", "254712345678", "712345678",
    "0110 123 456", "(0712)-345-678",
])
def test_kenyan_numbers_normalise(raw):
    assert mpesa_client.normalize_phone(raw)[:3] == "254"
    assert len(mpesa_client.normalize_phone(raw)) == 12


@pytest.mark.parametrize("raw", ["", "12345", "0812345678", "+255712345678", "07123456789"])
def test_other_numbers_are_refused(raw):
    with pytest.raises(ValueError):
        mpesa_client.normalize_phone(raw)


def test_callback_parsing_reads_success_and_failure():
    ok = mpesa_client.parse_stk_callback(callback("ws_1"))
    assert ok.succeeded and ok.amount == 800 and ok.receipt == "SGR7XYZ123"

    cancelled = mpesa_client.parse_stk_callback(callback("ws_1", code=1032))
    assert not cancelled.succeeded and cancelled.receipt is None

    with pytest.raises(ValueError):
        mpesa_client.parse_stk_callback({"hello": "world"})


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@pytest.fixture
def mpesa_env(monkeypatch):
    for name, value in {
        "MPESA_ENV": "sandbox", "MPESA_CONSUMER_KEY": "key", "MPESA_CONSUMER_SECRET": "secret",
        "MPESA_SHORTCODE": "174379", "MPESA_PASSKEY": "pass",
        "MPESA_CALLBACK_BASE_URL": "https://api.example.com/", "MPESA_CALLBACK_TOKEN": TOKEN,
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.delenv("MPESA_TRANSACTION_TYPE", raising=False)
    monkeypatch.delenv("MPESA_PARTY_B", raising=False)
    return monkeypatch


def test_paybill_pays_into_the_shortcode(mpesa_env):
    config = mpesa_client.load_config()
    assert config.transaction_type == "CustomerPayBillOnline"
    assert config.party_b == "174379"
    assert config.callback_url == f"https://api.example.com/payments/mpesa/callback/{TOKEN}"


def test_buy_goods_pays_into_the_till(mpesa_env):
    mpesa_env.setenv("MPESA_TRANSACTION_TYPE", "CustomerBuyGoodsOnline")
    mpesa_env.setenv("MPESA_PARTY_B", "600000")
    config = mpesa_client.load_config()
    assert config.shortcode == "174379" and config.party_b == "600000"


def test_buy_goods_without_a_till_is_not_configured(mpesa_env):
    mpesa_env.setenv("MPESA_TRANSACTION_TYPE", "CustomerBuyGoodsOnline")
    with pytest.raises(mpesa_client.MpesaNotConfigured, match="MPESA_PARTY_B"):
        mpesa_client.load_config()


def test_unknown_transaction_type_is_not_configured(mpesa_env):
    mpesa_env.setenv("MPESA_TRANSACTION_TYPE", "BuyGoods")
    with pytest.raises(mpesa_client.MpesaNotConfigured, match="MPESA_TRANSACTION_TYPE"):
        mpesa_client.load_config()


# ---------------------------------------------------------------------------
# Renewal windows
# ---------------------------------------------------------------------------

NOW = datetime(2026, 10, 4, 12, 0)


def sub(membership, status=SubscriptionStatus.ACTIVE, ends_in_days=10):
    return types.SimpleNamespace(
        membership=membership, membership_id=membership.id,
        subscription_status=status,
        subscription_start_date=NOW - timedelta(days=20),
        subscription_end_date=NOW + timedelta(days=ends_in_days),
    )


def plan(price, ident):
    return types.SimpleNamespace(id=ident, membership_price=price, billing_cycle=BillingCycle.MONTHLY)


PLUS, ELITE = plan(600, "plus"), plan(800, "elite")


def test_first_payment_starts_now():
    window = renewal_window(None, ELITE, NOW)
    assert (window.start, window.end) == (NOW, NOW + timedelta(days=30))


def test_renewing_early_stacks_on_the_current_period():
    window = renewal_window(sub(ELITE, ends_in_days=10), ELITE, NOW)
    assert window.end == NOW + timedelta(days=40)


def test_paying_during_a_trial_keeps_the_trial_days():
    window = renewal_window(sub(ELITE, SubscriptionStatus.TRIAL, ends_in_days=5), ELITE, NOW)
    assert window.end == NOW + timedelta(days=35)


def test_upgrading_credits_unused_paid_days_at_the_old_price():
    window = renewal_window(sub(PLUS, ends_in_days=16), ELITE, NOW)
    assert window.credit_days == 12  # 16 × 600 / 800
    assert window.end == NOW + timedelta(days=42)


def test_upgrading_from_a_trial_credits_nothing():
    window = renewal_window(sub(PLUS, SubscriptionStatus.TRIAL, ends_in_days=10), ELITE, NOW)
    assert window.credit_days == 0


@pytest.mark.parametrize("status,ends", [
    (SubscriptionStatus.GRACE_PERIOD, 5),   # borrowed days are not stacked
    (SubscriptionStatus.EXPIRED, -3),
    (SubscriptionStatus.ACTIVE, -1),        # ended, expiry job not yet run
])
def test_lapsed_or_grace_starts_now(status, ends):
    window = renewal_window(sub(ELITE, status, ends_in_days=ends), ELITE, NOW)
    assert window.end == NOW + timedelta(days=30)


# ---------------------------------------------------------------------------
# Checkout, callback, status
# ---------------------------------------------------------------------------


def test_free_user_has_no_paid_features(db, plans):
    status = status_of(db)
    assert status.tier == "free"
    assert set(status.features.values()) == {"none"}
    assert status.trial_available is True


def test_checkout_pushes_and_hides_the_request_id(db, plans, daraja):
    code, body = body_of(checkout(db, plans.elite))

    assert code == 200
    assert daraja.pushes[0]["phone"] == "254712345678"
    assert daraja.pushes[0]["amount"] == 800
    payment = only_payment(db)
    assert payment.payment_status == PaymentStatus.PENDING
    assert payment.provider_request_id == "ws_CO_1"
    assert "ws_CO_1" not in json.dumps(body)
    assert body["payload"]["tier"] == "elite"


def test_a_second_prompt_is_refused_while_one_is_open(db, plans, daraja):
    checkout(db, plans.elite)
    code, _ = body_of(checkout(db, plans.elite))
    assert code == 409
    assert len(daraja.pushes) == 1


def test_successful_callback_grants_the_tier_once(db, plans, daraja):
    checkout(db, plans.elite)

    assert payments.mpesa_callback(TOKEN, callback("ws_CO_1"), db) == {"ResultCode": 0, "ResultDesc": "Accepted"}
    status = status_of(db)
    assert status.tier == "elite"
    assert set(status.features.values()) == {"full"}
    first_end = status.subscription_end_date

    # Safaricom retries; a replay must not add another month.
    payments.mpesa_callback(TOKEN, callback("ws_CO_1"), db)
    assert status_of(db).subscription_end_date == first_end

    payment = only_payment(db)
    assert payment.payment_status == PaymentStatus.COMPLETED
    assert payment.payment_reference == "SGR7XYZ123"
    assert payment.subscription_id is not None


def test_callback_with_the_wrong_token_changes_nothing(db, plans, daraja):
    checkout(db, plans.elite)
    response = payments.mpesa_callback("guess", callback("ws_CO_1"), db)

    assert response.status_code == 404
    assert only_payment(db).payment_status == PaymentStatus.PENDING
    assert status_of(db).tier == "free"


def test_short_payment_is_refused(db, plans, daraja):
    checkout(db, plans.elite)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=1), db)

    assert only_payment(db).payment_status == PaymentStatus.FAILED
    assert status_of(db).tier == "free"


def test_cancelled_prompt_fails_the_payment(db, plans, daraja):
    checkout(db, plans.plus)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", code=1032), db)

    payment = only_payment(db)
    assert payment.payment_status == PaymentStatus.FAILED
    assert "cancelled" in payment.failure_reason
    assert status_of(db).tier == "free"


def test_poll_settles_a_payment_whose_callback_never_came(db, plans, daraja):
    _, body = body_of(checkout(db, plans.plus))
    payment_id = body["payload"]["payment_id"]

    # Young payments are only read, not queried.
    _, early = body_of(asyncio.run(payments.payment_status(PaymentGet(payment_id=payment_id), db, USER)))
    assert early["payload"]["payment_status"] == "pending"

    only_payment(db).created_at = datetime.utcnow() - timedelta(seconds=30)
    db.commit()
    daraja.query_result = mpesa_client.StkQueryResult(result_code=0, result_desc="processed")

    _, done = body_of(asyncio.run(payments.payment_status(PaymentGet(payment_id=payment_id), db, USER)))
    assert done["payload"]["payment_status"] == "completed"
    assert done["payload"]["subscription_end_date"] is not None
    assert status_of(db).tier == "plus"

    # The late callback adds the receipt the query could not, and nothing else.
    end = status_of(db).subscription_end_date
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=600, receipt="SGR000LATE"), db)
    assert only_payment(db).payment_reference == "SGR000LATE"
    assert status_of(db).subscription_end_date == end


def test_someone_elses_payment_is_not_found(db, plans, daraja):
    _, body = body_of(checkout(db, plans.plus))
    response = asyncio.run(payments.payment_status(
        PaymentGet(payment_id=body["payload"]["payment_id"]), db, OTHER
    ))
    assert response.status_code == 404


def test_daraja_refusal_fails_the_payment(db, plans, daraja):
    daraja.push_error = mpesa_client.MpesaError("Invalid PhoneNumber")
    code, body = body_of(checkout(db, plans.plus))

    assert code == 502
    assert body["message"] == "Invalid PhoneNumber"
    assert only_payment(db).payment_status == PaymentStatus.FAILED


def test_unconfigured_payments_answer_503(db, plans, daraja):
    daraja.push_error = mpesa_client.MpesaNotConfigured("missing")
    code, _ = body_of(checkout(db, plans.plus))
    assert code == 503


def test_bad_phone_is_refused_before_daraja(db, plans, daraja):
    code, _ = body_of(checkout(db, plans.plus, phone="12345"))
    assert code == 400
    assert daraja.pushes == []


# ---------------------------------------------------------------------------
# Trials, cancelling, expiry
# ---------------------------------------------------------------------------


def test_one_trial_per_user(db, plans):
    first = subscriptions.start_trial(StartTrialRequest(membership_id=plans.elite.id), db, USER)
    assert first.status == "success"
    assert status_of(db).tier == "elite"
    assert status_of(db).trial_available is False

    again = subscriptions.start_trial(StartTrialRequest(membership_id=plans.plus.id), db, USER)
    assert again.status_code == 409


def test_trial_unlocks_only_its_tier(db, plans):
    subscriptions.start_trial(StartTrialRequest(membership_id=plans.plus.id), db, USER)
    features = status_of(db).features
    assert features["pantry"] == "full"
    assert features["athlete_zero"] == "none"


def test_cancel_keeps_the_period(db, plans, daraja):
    checkout(db, plans.elite)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1"), db)

    response = subscriptions.cancel_subscription(SubscriptionCancel(), db, USER)
    assert response.status == "success"
    status = status_of(db)
    assert status.tier == "elite"
    assert status.auto_renew is False


def test_expiry_job_ends_trials_without_grace(db, plans):
    subscriptions.start_trial(StartTrialRequest(membership_id=plans.elite.id), db, USER)
    subscription = db.query(SubscriptionModel).one()
    subscription.subscription_end_date = datetime.utcnow() - timedelta(minutes=1)
    db.commit()

    subscriptions.process_subscription_expiry(db)

    assert subscription.subscription_status == SubscriptionStatus.EXPIRED
    status = status_of(db)
    assert status.tier == "free"
    assert status.features["athlete_zero"] == "read_only"
    [alert] = db.query(AlertModel).all()
    assert (alert.alert_type, alert.title) == ("subscription_ended", "Utakula Elite has ended")


def _quiet(monkeypatch):
    from controllers.helpers import push
    sent = []
    monkeypatch.setattr(push, "send_push", lambda db, user_id, title, body, data=None: sent.append(title) or True)
    return sent


def test_a_plan_that_will_not_renew_is_warned_about_once(db, plans, monkeypatch):
    sent = _quiet(monkeypatch)
    subscriptions.start_trial(StartTrialRequest(membership_id=plans.plus.id), db, USER)
    subscription = db.query(SubscriptionModel).one()
    subscription.subscription_end_date = datetime.utcnow() + timedelta(days=2)
    db.commit()

    subscriptions.process_subscription_expiry(db)
    subscriptions.process_subscription_expiry(db)

    [alert] = db.query(AlertModel).all()
    assert alert.alert_type == "subscription_ending"
    assert alert.title.startswith("Your free trial ends")
    assert len(sent) == 1


def test_a_plan_renewing_by_itself_is_not_warned_about(db, plans, daraja, monkeypatch):
    _quiet(monkeypatch)
    checkout(db, plans.elite)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1"), db)
    subscription = db.query(SubscriptionModel).one()
    subscription.subscription_end_date = datetime.utcnow() + timedelta(days=2)
    db.commit()

    subscriptions.process_subscription_expiry(db)

    assert db.query(AlertModel).count() == 0


def test_a_lapsed_renewal_says_how_long_the_grace_lasts(db, plans, daraja, monkeypatch):
    _quiet(monkeypatch)
    checkout(db, plans.elite)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1"), db)
    subscription = db.query(SubscriptionModel).one()
    subscription.subscription_end_date = datetime.utcnow() - timedelta(minutes=1)
    db.commit()

    subscriptions.process_subscription_expiry(db)

    [alert] = db.query(AlertModel).all()
    assert (alert.alert_type, alert.title) == ("subscription_grace", "Utakula Elite didn't renew")
    assert alert.body.startswith("Pay by ")


def test_access_ends_at_the_end_date_even_before_the_job_runs(db, plans, daraja):
    checkout(db, plans.elite)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1"), db)
    subscription = db.query(SubscriptionModel).one()
    subscription.subscription_end_date = datetime.utcnow() - timedelta(minutes=1)
    db.commit()

    assert subscription.subscription_status == SubscriptionStatus.ACTIVE
    assert access_summary(subscription)["athlete_zero"] == "read_only"


def test_lapsed_user_can_buy_again(db, plans, daraja):
    test_expiry_job_ends_trials_without_grace(db, plans)
    checkout(db, plans.plus)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1", amount=600), db)
    assert status_of(db).tier == "plus"


# ---------------------------------------------------------------------------
# Serialisation — these models name their key `id`, the wire says otherwise
# ---------------------------------------------------------------------------


def test_read_schemas_accept_the_orm_models(db, plans, daraja):
    assert MembershipRead.model_validate(plans.plus).membership_id

    checkout(db, plans.elite)
    payments.mpesa_callback(TOKEN, callback("ws_CO_1"), db)

    assert SubscriptionRead.model_validate(db.query(SubscriptionModel).one()).subscription_id
    read = PaymentRead.model_validate(only_payment(db))
    assert read.payment_id and read.metadata["period_end"]


def test_admin_status_reports_every_feature_open(db, plans):
    status = subscriptions.check_subscription_status(db, {**USER, "role": "admin"})
    assert status.is_admin is True
    assert set(status.features.values()) == {"full"}
    # Still honest about what they pay for.
    assert status.tier == "free"
