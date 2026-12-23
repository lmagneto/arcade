import hashlib
import hmac
import json
import time
import uuid
from decimal import Decimal as D
from unittest.mock import patch

from django.core.cache import cache
from rest_framework.test import APITestCase

from accounts.models import User
from tenants.models import OwnerAccount
from wallets.models import SubscriptionPayment, Wallet

ENV = {
    "PAYMENT_PROVIDER": "mullahc",
    "MULLAHC_PUBLIC_KEY": "sbx_pub",
    "MULLAHC_SECRET_KEY": "sbx_secret",
    "MULLAHC_CALLBACK_BASE_URL": "https://api.example.com",
}


class Reply:
    def __init__(self, body, status=200):
        self.status_code, self.body = status, body

    def json(self):
        return self.body


@patch.dict("os.environ", ENV)
class MullahcTests(APITestCase):
    def setUp(self):
        cache.clear()
        user = User.objects.create_user(username="own", password="x", role=User.Role.OWNER)
        owner = OwnerAccount.objects.create(name="own", user=user)
        self.wallet = Wallet.objects.create(owner_account=owner)
        Wallet.objects.create(platform_reserve=True, available_balance=D("5000"))
        self.client.force_authenticate(user)
        self.sent = []
        self.status = {"status": "success", "amount": "150", "currency": "KES"}

    def mullahc(self, method, url, **kwargs):
        self.sent.append((url, kwargs.get("json")))
        if url.endswith("/access-token"):
            return Reply({"status": "success", "token": "t", "expires_in": 3600})
        if url.endswith("/direct-charge"):
            return Reply({"status": "success", "data": {"reference": "TRX1"}})
        payment = SubscriptionPayment.objects.get()
        return Reply({"status": "success", "data": {
            "transaction_id": str(payment.id), **self.status,
        }})

    def webhook(self, payment_id, secret="sbx_secret"):
        raw = json.dumps({"event": "payment.succeeded", "data": {
            "transaction_id": payment_id, "reference": "TRX1",
        }}).encode()
        stamp = str(int(time.time()))
        signature = hmac.new(
            secret.encode(), stamp.encode() + b"." + raw, hashlib.sha256
        ).hexdigest()
        return self.client.generic(
            "POST", "/api/wallets/mullahc/webhook/", raw, "application/json",
            HTTP_X_MULLAHC_TIMESTAMP=stamp,
            HTTP_X_MULLAHC_SIGNATURE=f"sha256={signature}",
        )

    def pay(self):
        return self.client.post("/api/wallets/owner/subscriptions/", {
            "amount": "1000", "phone": "0712345678",
            "idempotency_key": str(uuid.uuid4()),
        }, format="json")

    def balance(self):
        self.wallet.refresh_from_db()
        return self.wallet.available_balance

    def test_signed_webhook_funds_once(self):
        with patch("requests.request", side_effect=self.mullahc):
            r = self.pay()
            self.assertEqual(r.status_code, 201, r.data)
            url, body = self.sent[1]
            self.assertIn("/api/merchant/sandbox/direct-charge", url)
            self.assertEqual(
                (body["amount"], body["phone"], body["fee_bearer"]),
                (150, "+254712345678", "merchant"),
            )
            self.assertEqual(self.webhook(r.data["id"], "wrong").status_code, 401)
            self.assertEqual(self.balance(), 0)
            self.webhook(r.data["id"])
            self.webhook(r.data["id"])
        self.assertEqual(self.balance(), D("1000"))

    def test_wrong_amount_is_not_funded(self):
        self.status["amount"] = "1"
        with patch("requests.request", side_effect=self.mullahc):
            self.webhook(self.pay().data["id"])
        self.assertEqual(self.balance(), 0)
        self.assertEqual(SubscriptionPayment.objects.get().status, "PENDING")
