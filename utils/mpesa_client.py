"""Safaricom Daraja: Lipa na M-PESA Online (STK push) and its status query.

Three calls, all the payment flow needs:

* ``stk_push`` puts a PIN prompt on the customer's phone and returns the
  CheckoutRequestID that every later message about the attempt carries.
* The result arrives at our callback URL a few seconds to a minute later —
  see ``parse_stk_callback``.
* ``stk_query`` asks for that result directly, for when the callback is late or
  never comes. Callbacks are not guaranteed, so a payment flow that relies on
  them alone eventually strands a customer who paid.

Configuration comes from the environment:

    MPESA_ENV                sandbox | production (default sandbox)
    MPESA_CONSUMER_KEY       from the Daraja app
    MPESA_CONSUMER_SECRET
    MPESA_SHORTCODE          the paybill, or the store number for a till
    MPESA_PASSKEY            the Lipa na M-PESA Online passkey
    MPESA_TRANSACTION_TYPE   CustomerPayBillOnline (default) | CustomerBuyGoodsOnline
    MPESA_PARTY_B            the till number; required for buy goods, unused for a paybill
    MPESA_CALLBACK_BASE_URL  public https origin of this server
    MPESA_CALLBACK_TOKEN     long random secret, made part of the callback path
"""

import base64
import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

import httpx

logger = logging.getLogger(__name__)

_BASE_URLS = {
    "sandbox": "https://sandbox.safaricom.co.ke",
    "production": "https://api.safaricom.co.ke",
}

# Daraja timestamps are Nairobi local time; a UTC timestamp produces a password
# that is wrong for three hours of every day.
_NAIROBI = ZoneInfo("Africa/Nairobi")

_TIMEOUT = httpx.Timeout(30.0)

PAYBILL = "CustomerPayBillOnline"
BUY_GOODS = "CustomerBuyGoodsOnline"


class MpesaError(Exception):
    """Daraja refused or could not be reached. The message is safe to show."""


class MpesaNotConfigured(MpesaError):
    pass


@dataclass(frozen=True)
class MpesaConfig:
    base_url: str
    consumer_key: str
    consumer_secret: str
    shortcode: str
    passkey: str
    transaction_type: str
    party_b: str
    callback_base_url: str
    callback_token: str

    @property
    def callback_url(self) -> str:
        return f"{self.callback_base_url.rstrip('/')}/payments/mpesa/callback/{self.callback_token}"


def load_config() -> MpesaConfig:
    env = os.getenv("MPESA_ENV", "sandbox").lower()
    required = {
        "MPESA_CONSUMER_KEY": os.getenv("MPESA_CONSUMER_KEY"),
        "MPESA_CONSUMER_SECRET": os.getenv("MPESA_CONSUMER_SECRET"),
        "MPESA_SHORTCODE": os.getenv("MPESA_SHORTCODE"),
        "MPESA_PASSKEY": os.getenv("MPESA_PASSKEY"),
        "MPESA_CALLBACK_BASE_URL": os.getenv("MPESA_CALLBACK_BASE_URL"),
        "MPESA_CALLBACK_TOKEN": os.getenv("MPESA_CALLBACK_TOKEN"),
    }
    missing = [name for name, value in required.items() if not value]
    if missing or env not in _BASE_URLS:
        raise MpesaNotConfigured(
            "M-PESA payments are not configured"
            + (f": missing {', '.join(missing)}" if missing else f": unknown MPESA_ENV {env!r}")
        )

    shortcode = required["MPESA_SHORTCODE"]
    transaction_type = os.getenv("MPESA_TRANSACTION_TYPE", PAYBILL)
    if transaction_type not in (PAYBILL, BUY_GOODS):
        raise MpesaNotConfigured(
            f"M-PESA payments are not configured: unknown MPESA_TRANSACTION_TYPE {transaction_type!r}"
        )
    # A till is paid into PartyB while the store number signs the request. Left
    # to default to the store number, every push would be refused by Daraja with
    # an error that does not say why.
    party_b = os.getenv("MPESA_PARTY_B")
    if transaction_type == BUY_GOODS and not party_b:
        raise MpesaNotConfigured(
            "M-PESA payments are not configured: buy goods needs MPESA_PARTY_B, the till number"
        )

    return MpesaConfig(
        base_url=_BASE_URLS[env],
        consumer_key=required["MPESA_CONSUMER_KEY"],
        consumer_secret=required["MPESA_CONSUMER_SECRET"],
        shortcode=shortcode,
        passkey=required["MPESA_PASSKEY"],
        transaction_type=transaction_type,
        party_b=party_b or shortcode,
        callback_base_url=required["MPESA_CALLBACK_BASE_URL"],
        callback_token=required["MPESA_CALLBACK_TOKEN"],
    )


# --------------------------------------------------------------------------
# Phone numbers
# --------------------------------------------------------------------------

_PHONE = re.compile(r"^(?:\+?254|0)?([17]\d{8})$")


def normalize_phone(raw: str) -> str:
    """Any common Kenyan spelling of a mobile number, as Daraja wants it.

    ``0712 345 678``, ``+254712345678``, ``254712345678`` and ``712345678`` all
    become ``254712345678``. Safaricom's newer ``01`` range is accepted the same
    way. Anything else is refused here rather than by Daraja, whose error for a
    bad number is a generic 400.
    """
    digits = re.sub(r"[\s\-()]", "", raw or "")
    match = _PHONE.match(digits)
    if not match:
        raise ValueError("Enter a Safaricom number like 0712 345 678.")
    return "254" + match.group(1)


def mask_phone(phone: str) -> str:
    """``254712345678`` → ``2547****5678``, for logs and stored metadata."""
    return phone[:4] + "****" + phone[-4:] if len(phone) >= 8 else "****"


# --------------------------------------------------------------------------
# Daraja calls
# --------------------------------------------------------------------------

_token_cache: dict[str, tuple[str, float]] = {}


def _timestamp() -> str:
    return datetime.now(_NAIROBI).strftime("%Y%m%d%H%M%S")


def _password(config: MpesaConfig, timestamp: str) -> str:
    raw = f"{config.shortcode}{config.passkey}{timestamp}".encode()
    return base64.b64encode(raw).decode()


async def _access_token(client: httpx.AsyncClient, config: MpesaConfig) -> str:
    """An OAuth token, reused until shortly before it expires (an hour)."""
    cached = _token_cache.get(config.consumer_key)
    if cached and cached[1] > time.monotonic():
        return cached[0]

    response = await client.get(
        f"{config.base_url}/oauth/v1/generate",
        params={"grant_type": "client_credentials"},
        auth=(config.consumer_key, config.consumer_secret),
    )
    if response.status_code != 200:
        logger.error("Daraja auth failed: %s %s", response.status_code, response.text[:300])
        raise MpesaError("M-PESA is not reachable right now. Try again shortly.")

    body = response.json()
    token = body["access_token"]
    ttl = int(body.get("expires_in", 3599))
    _token_cache[config.consumer_key] = (token, time.monotonic() + ttl - 60)
    return token


@dataclass(frozen=True)
class StkPushResult:
    checkout_request_id: str
    merchant_request_id: str
    customer_message: str


async def stk_push(
    *,
    phone: str,
    amount: int,
    account_reference: str,
    description: str,
    config: Optional[MpesaConfig] = None,
) -> StkPushResult:
    """Send the PIN prompt. ``phone`` must already be normalised."""
    config = config or load_config()
    timestamp = _timestamp()

    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        token = await _access_token(client, config)
        response = await client.post(
            f"{config.base_url}/mpesa/stkpush/v1/processrequest",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "BusinessShortCode": config.shortcode,
                "Password": _password(config, timestamp),
                "Timestamp": timestamp,
                "TransactionType": config.transaction_type,
                "Amount": amount,
                "PartyA": phone,
                "PartyB": config.party_b,
                "PhoneNumber": phone,
                "CallBackURL": config.callback_url,
                # Daraja truncates silently past these lengths.
                "AccountReference": account_reference[:12],
                "TransactionDesc": description[:13],
            },
        )

    body = _json(response)
    if response.status_code != 200 or str(body.get("ResponseCode")) != "0":
        logger.error("STK push refused: %s %s", response.status_code, body)
        raise MpesaError(
            body.get("errorMessage")
            or body.get("ResponseDescription")
            or "M-PESA could not send the payment prompt. Check the number and try again."
        )

    return StkPushResult(
        checkout_request_id=body["CheckoutRequestID"],
        merchant_request_id=body.get("MerchantRequestID", ""),
        customer_message=body.get("CustomerMessage", "Check your phone to enter your M-PESA PIN."),
    )


@dataclass(frozen=True)
class StkQueryResult:
    # None while the customer has not answered yet.
    result_code: Optional[int]
    result_desc: str

    @property
    def pending(self) -> bool:
        return self.result_code is None


async def stk_query(checkout_request_id: str, config: Optional[MpesaConfig] = None) -> StkQueryResult:
    """Ask Daraja how an STK push ended."""
    config = config or load_config()
    timestamp = _timestamp()

    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        token = await _access_token(client, config)
        response = await client.post(
            f"{config.base_url}/mpesa/stkpushquery/v1/query",
            headers={"Authorization": f"Bearer {token}"},
            json={
                "BusinessShortCode": config.shortcode,
                "Password": _password(config, timestamp),
                "Timestamp": timestamp,
                "CheckoutRequestID": checkout_request_id,
            },
        )

    body = _json(response)

    # While the prompt is still on the phone Daraja answers with an *error*
    # (500.001.1001, "The transaction is being processed") rather than a result.
    if "ResultCode" not in body:
        if response.status_code >= 500 or "processed" in str(body.get("errorMessage", "")).lower():
            return StkQueryResult(result_code=None, result_desc=body.get("errorMessage", "Pending"))
        logger.error("STK query refused: %s %s", response.status_code, body)
        raise MpesaError("Could not check the payment with M-PESA right now.")

    return StkQueryResult(
        result_code=int(body["ResultCode"]),
        result_desc=str(body.get("ResultDesc", "")),
    )


def _json(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


# --------------------------------------------------------------------------
# Callback
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class StkCallback:
    checkout_request_id: str
    result_code: int
    result_desc: str
    amount: Optional[float] = None
    receipt: Optional[str] = None
    phone: Optional[str] = None

    @property
    def succeeded(self) -> bool:
        return self.result_code == 0


def parse_stk_callback(body: dict) -> StkCallback:
    """Read Daraja's callback envelope. Raises ValueError on anything else.

    A success carries ``CallbackMetadata.Item`` as a list of name/value pairs;
    a failure (cancelled, wrong PIN, timed out) has no metadata at all.
    """
    try:
        callback = body["Body"]["stkCallback"]
        checkout_request_id = str(callback["CheckoutRequestID"])
        result_code = int(callback["ResultCode"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"Not an STK callback: {exc}") from exc

    items = {
        item.get("Name"): item.get("Value")
        for item in (callback.get("CallbackMetadata") or {}).get("Item", [])
        if isinstance(item, dict)
    }
    amount = items.get("Amount")

    return StkCallback(
        checkout_request_id=checkout_request_id,
        result_code=result_code,
        result_desc=str(callback.get("ResultDesc", "")),
        amount=float(amount) if amount is not None else None,
        receipt=items.get("MpesaReceiptNumber"),
        phone=str(items["PhoneNumber"]) if items.get("PhoneNumber") is not None else None,
    )
