import uuid
from decimal import Decimal as D
from unittest.mock import patch

from rest_framework.test import APITestCase

from accounts.models import User
from tenants.models import OwnerAccount
from wallets.models import SubscriptionPayment, Wallet
from wallets.subscriptions import callback_token

URL = "/api/wallets/owner/subscriptions/"


@patch("wallets.mpesa.stk_push", return_value=("m1", "ws_1"))
class SubscriptionTests(APITestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username="own", password="x", role=User.Role.OWNER
        )
        self.owner = OwnerAccount.objects.create(name="own", user=self.user)
        self.wallet = Wallet.objects.create(owner_account=self.owner)
        self.reserve = Wallet.objects.create(
            platform_reserve=True, available_balance=D("5000")
        )
        self.client.force_authenticate(self.user)

    def pay(self, amount="1001"):
        return self.client.post(URL, {
            "amount": amount, "phone": "0712 345 678",
            "idempotency_key": str(uuid.uuid4()),
        }, format="json")

    def callback(self, payment_id, token=None):
        return self.client.post(
            f"/api/wallets/mpesa/callback/{payment_id}/"
            f"{token or callback_token(payment_id)}/",
            {"Body": {"stkCallback": {
                "CheckoutRequestID": "ws_1", "ResultCode": 0,
                "CallbackMetadata": {"Item": [
                    {"Name": "MpesaReceiptNumber", "Value": "ABC123"}
                ]},
            }}}, format="json",
        )

    def balance(self):
        self.wallet.refresh_from_db()
        return self.wallet.available_balance

    def test_confirmed_payment_funds_once(self, push):
        r = self.pay()
        self.assertEqual(r.status_code, 201, r.data)
        self.assertEqual(r.data["fee_amount"], 151)  # 150.15 rounded up
        self.assertEqual(push.call_args.kwargs["amount"], 151)
        self.assertEqual(push.call_args.kwargs["phone"], "254712345678")
        self.assertEqual(self.balance(), 0)
        with patch("wallets.mpesa.stk_query", return_value=("PAID", "ok")):
            self.callback(r.data["id"])
            self.callback(r.data["id"])
        self.assertEqual(self.balance(), D("1001"))

    def test_callback_alone_is_not_proof(self, push):
        pid = self.pay().data["id"]
        self.assertEqual(self.callback(pid, "wrong").status_code, 404)
        with patch("wallets.mpesa.stk_query", return_value=("PENDING", "")):
            self.callback(pid)
        self.assertEqual(self.balance(), 0)
        with patch("wallets.mpesa.stk_query", return_value=("FAILED", "cancelled")):
            self.callback(pid)
        self.assertEqual(SubscriptionPayment.objects.get().status, "FAILED")
        self.assertEqual(self.balance(), 0)

    def test_paid_but_reserve_empty_is_retried(self, push):
        self.pay()
        Wallet.objects.filter(pk=self.reserve.pk).update(available_balance=0)
        with patch("wallets.mpesa.stk_query", return_value=("PAID", "ok")):
            self.assertEqual(self.client.get(URL).data["payments"][0]["status"], "PAID")
            Wallet.objects.filter(pk=self.reserve.pk).update(available_balance=2000)
            self.assertEqual(
                self.client.get(URL).data["payments"][0]["status"], "COMPLETED"
            )
        self.assertEqual(self.balance(), D("1001"))

    def test_guards(self, push):
        self.assertEqual(self.pay("6000").status_code, 409)  # reserve too small
        self.assertEqual(self.pay().status_code, 201)
        self.assertEqual(self.pay().status_code, 409)  # prompt already waiting
        self.assertEqual(push.call_count, 1)
