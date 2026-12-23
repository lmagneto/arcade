"""Mullahc merchant API: phone prompt, status check and webhook signature."""

import hashlib
import hmac
import os
import time

import requests
from django.core.cache import cache

from wallets.mpesa import MpesaError, MpesaRejected

LIVE_BASE = "https://mullahc.com/api/merchant"
TIMEOUT = 45


def config():
    public = os.getenv("MULLAHC_PUBLIC_KEY", "").strip()
    secret = os.getenv("MULLAHC_SECRET_KEY", "").strip()
    if not (public and secret):
        raise MpesaRejected("Mullahc payments are not configured on the server.")
    live = os.getenv("MULLAHC_ENV", "sandbox").strip().lower() == "production"
    return {
        "public_key": public,
        "secret_key": secret,
        "base": LIVE_BASE if live else f"{LIVE_BASE}/sandbox",
    }


def _message(body, fallback):
    message = body.get("message")
    if isinstance(message, list):
        message = " ".join(map(str, message))
    return str(message or fallback)[:255]


def _send(method, url, **kwargs):
    try:
        response = requests.request(
            method, url, timeout=TIMEOUT,
            headers={"Accept": "application/json", **kwargs.pop("headers", {})},
            **kwargs,
        )
        body = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise MpesaError("Mullahc did not respond.") from exc
    return response.status_code, body if isinstance(body, dict) else {}


def _token(cfg, fresh=False):
    key = "mullahc:" + hashlib.sha256(
        f"{cfg['base']}|{cfg['public_key']}|{cfg['secret_key']}".encode()
    ).hexdigest()
    token = None if fresh else cache.get(key)
    if token:
        return token
    try:
        _, body = _send("POST", f"{cfg['base']}/access-token", data={
            "public_key": cfg["public_key"], "secret_key": cfg["secret_key"],
        })
    except MpesaError as exc:
        # No payment has been requested yet.
        raise MpesaRejected("Could not sign in to Mullahc.") from exc
    if not body.get("token"):
        raise MpesaRejected(_message(body, "Mullahc did not accept the API keys."))
    cache.set(key, body["token"], max(60, int(body.get("expires_in", 3600)) - 120))
    return body["token"]


def _call(method, path, **kwargs):
    cfg = config()
    for fresh in (False, True):
        status, body = _send(
            method, cfg["base"] + path,
            headers={"Authorization": f"Bearer {_token(cfg, fresh)}"}, **kwargs,
        )
        if status != 401:
            break
    if status >= 500:
        raise MpesaError(_message(body, "Mullahc had a server error."))
    if not 200 <= status < 300 or body.get("status") == "error":
        raise MpesaRejected(_message(body, "Mullahc refused the request."))
    return body


def direct_charge(*, phone, amount, transaction_id, ipn_url):
    """Send the prompt and return Mullahc's payment reference."""
    payload = {
        "amount": amount,
        "currency": "KES",
        "transaction_id": transaction_id,
        "description": "Arcade subscription",
        "phone": f"+{phone}",
        "gateway": "mpesa",
        # The customer pays exactly the 15% shown; Mullahc's fee is ours.
        "fee_bearer": "merchant",
    }
    if ipn_url.startswith("https://"):
        payload["ipn_url"] = ipn_url
    body = _call("POST", "/direct-charge", json=payload)
    data = body.get("data") or {}
    reference = data.get("reference") or body.get("reference")
    if not reference:
        raise MpesaError("Mullahc returned no payment reference.")
    return str(reference)


def payment(reference):
    return _call("GET", f"/payment/{requests.utils.quote(reference, safe='')}").get(
        "data"
    ) or {}


def valid_signature(raw_body, timestamp, signature):
    try:
        secret = config()["secret_key"]
        if abs(time.time() - int(timestamp)) > 300:
            return False
    except (MpesaRejected, ValueError, TypeError):
        return False
    expected = "sha256=" + hmac.new(
        secret.encode(), timestamp.encode() + b"." + raw_body, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected.encode(), str(signature).encode())
