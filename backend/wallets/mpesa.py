"""Minimal Safaricom Daraja client for STK push (M-PESA Express)."""

import base64
import os
from datetime import datetime, timedelta, timezone

import requests

NAIROBI = timezone(timedelta(hours=3))
TIMEOUT = 20
MAX_STK_AMOUNT = 250_000
# Result codes that mean the payment will not happen. Anything else that is
# not "0" is treated as still pending, so a slow payment is never written off.
FAILED_CODES = {"1", "1019", "1025", "1032", "1037", "2001", "9999"}


class MpesaError(Exception):
    pass


class MpesaRejected(MpesaError):
    """Safaricom answered and refused the request: no prompt was sent."""


def config():
    values = {
        key: os.getenv(f"MPESA_{key.upper()}", "").strip()
        for key in (
            "consumer_key", "consumer_secret", "shortcode", "passkey",
            "callback_base_url",
        )
    }
    if not all(values.values()):
        raise MpesaRejected("M-PESA payments are not configured on the server.")
    live = os.getenv("MPESA_ENV", "sandbox").strip().lower() == "production"
    values["host"] = (
        "https://api.safaricom.co.ke" if live
        else "https://sandbox.safaricom.co.ke"
    )
    values["transaction_type"] = os.getenv(
        "MPESA_TRANSACTION_TYPE", "CustomerPayBillOnline"
    )
    # For a till (Buy Goods), PartyB is the till number.
    values["party_b"] = os.getenv("MPESA_PARTY_B") or values["shortcode"]
    return values


def _post(cfg, path, payload):
    try:
        auth = requests.get(
            f"{cfg['host']}/oauth/v1/generate?grant_type=client_credentials",
            auth=(cfg["consumer_key"], cfg["consumer_secret"]),
            timeout=TIMEOUT,
        )
        auth.raise_for_status()
        token = auth.json()["access_token"]
    except (requests.RequestException, ValueError, KeyError) as exc:
        raise MpesaRejected("Could not sign in to M-PESA.") from exc

    try:
        response = requests.post(
            f"{cfg['host']}{path}",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=TIMEOUT,
        )
        return response.status_code, response.json()
    except (requests.RequestException, ValueError) as exc:
        raise MpesaError("M-PESA did not respond.") from exc


def _signed(cfg):
    stamp = datetime.now(NAIROBI).strftime("%Y%m%d%H%M%S")
    raw = f"{cfg['shortcode']}{cfg['passkey']}{stamp}".encode()
    return {
        "BusinessShortCode": cfg["shortcode"],
        "Password": base64.b64encode(raw).decode(),
        "Timestamp": stamp,
    }


def stk_push(*, phone, amount, callback_path, reference):
    cfg = config()
    status, body = _post(cfg, "/mpesa/stkpush/v1/processrequest", {
        **_signed(cfg),
        "TransactionType": cfg["transaction_type"],
        "Amount": amount,
        "PartyA": phone,
        "PartyB": cfg["party_b"],
        "PhoneNumber": phone,
        "CallBackURL": cfg["callback_base_url"].rstrip("/") + callback_path,
        "AccountReference": reference[:12],
        "TransactionDesc": "Subscription",
    })
    if str(body.get("ResponseCode")) == "0" and body.get("CheckoutRequestID"):
        return body.get("MerchantRequestID", ""), body["CheckoutRequestID"]
    message = body.get("errorMessage") or "M-PESA rejected the request."
    if status < 500:
        raise MpesaRejected(message)
    raise MpesaError(message)


def stk_query(checkout_request_id):
    """Return ("PAID" | "FAILED" | "PENDING", description)."""
    cfg = config()
    _, body = _post(cfg, "/mpesa/stkpushquery/v1/query", {
        **_signed(cfg),
        "CheckoutRequestID": checkout_request_id,
    })
    code = str(body.get("ResultCode", ""))
    description = str(body.get("ResultDesc", ""))[:255]
    if code == "0":
        return "PAID", description
    if code in FAILED_CODES:
        return "FAILED", description
    return "PENDING", description
