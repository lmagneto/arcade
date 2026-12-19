import uuid
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from rest_framework.test import APIClient

from tenants.models import MajorAccount, MajorAccountCredential
from wallets.models import Wallet, LedgerEntry, LedgerTransaction


User = get_user_model()


class OwnerWalletFlowTests(TestCase):
    def setUp(self):
        self.client = APIClient()
        self.owner = User.objects.create_user(
            username="owner-one", password="StrongOwnerPass123!",
            role="MAJOR_OWNER",
        )
        self.other_owner = User.objects.create_user(
            username="owner-two", password="StrongOwnerPass123!",
            role="MAJOR_OWNER",
        )
        self.admin = User.objects.create_user(
            username="platform-admin", password="StrongAdminPass123!",
            role="PLATFORM_ADMIN", is_staff=True,
        )
        self.account_a = MajorAccount.objects.create(name="Account A", owner=self.owner)
        self.account_b = MajorAccount.objects.create(name="Account B", owner=self.owner)
        self.foreign_account = MajorAccount.objects.create(name="Foreign Account", owner=self.other_owner)
        self.owner_wallet = Wallet.objects.create(owner=self.owner, available_balance=Decimal("100.00"))
        self.other_owner_wallet = Wallet.objects.create(owner=self.other_owner, available_balance=Decimal("0.00"))
        self.wallet_a = Wallet.objects.create(major_account=self.account_a, available_balance=Decimal("20.00"))
        self.wallet_b = Wallet.objects.create(major_account=self.account_b, available_balance=Decimal("10.00"))
        self.foreign_wallet = Wallet.objects.create(major_account=self.foreign_account, available_balance=Decimal("5.00"))
        self.reserve = Wallet.objects.create(platform_reserve=True, available_balance=Decimal("500.00"))

    def authenticate(self, user):
        self.client.force_authenticate(user=user)

    def post(self, path, payload):
        return self.client.post(path, payload, format="json")

    def test_platform_admin_funds_owner_wallet_with_balanced_ledger(self):
        self.authenticate(self.admin)
        response = self.post("/api/wallets/platform/owners/fund/", {
            "owner_id": self.owner.pk, "amount": "50.00",
            "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.owner_wallet.refresh_from_db()
        self.reserve.refresh_from_db()
        self.assertEqual(self.owner_wallet.available_balance, Decimal("150.00"))
        self.assertEqual(self.reserve.available_balance, Decimal("450.00"))
        tx = LedgerTransaction.objects.get(reference=response.data["reference"])
        self.assertEqual(tx.transaction_type, LedgerTransaction.TransactionType.OWNER_FUNDING)
        self.assertEqual(tx.entries.count(), 2)
        self.assertEqual(sum((e.amount for e in tx.entries.all()), Decimal("0.00")), Decimal("100.00"))

    def test_owner_allocates_funds_to_owned_major_account(self):
        self.authenticate(self.owner)
        response = self.post("/api/wallets/owner/wallet/allocate/", {
            "major_account_id": str(self.account_a.pk), "amount": "25.50",
            "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.owner_wallet.refresh_from_db()
        self.wallet_a.refresh_from_db()
        self.assertEqual(self.owner_wallet.available_balance, Decimal("74.50"))
        self.assertEqual(self.wallet_a.available_balance, Decimal("45.50"))

    def test_owner_can_transfer_between_only_their_own_accounts(self):
        self.authenticate(self.owner)
        response = self.post("/api/wallets/owner/accounts/transfer/", {
            "source_major_account_id": str(self.account_a.pk),
            "destination_major_account_id": str(self.account_b.pk),
            "amount": "7.25", "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.wallet_a.refresh_from_db()
        self.wallet_b.refresh_from_db()
        self.assertEqual(self.wallet_a.available_balance, Decimal("12.75"))
        self.assertEqual(self.wallet_b.available_balance, Decimal("17.25"))

    def test_owner_cannot_transfer_to_another_owners_account(self):
        self.authenticate(self.owner)
        response = self.post("/api/wallets/owner/accounts/transfer/", {
            "source_major_account_id": str(self.account_a.pk),
            "destination_major_account_id": str(self.foreign_account.pk),
            "amount": "1.00", "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(response.status_code, 404)
        self.wallet_a.refresh_from_db()
        self.foreign_wallet.refresh_from_db()
        self.assertEqual(self.wallet_a.available_balance, Decimal("20.00"))
        self.assertEqual(self.foreign_wallet.available_balance, Decimal("5.00"))

    def test_insufficient_funds_and_invalid_amount_are_rejected(self):
        self.authenticate(self.owner)
        insufficient = self.post("/api/wallets/owner/wallet/allocate/", {
            "major_account_id": str(self.account_a.pk), "amount": "1000.00",
            "idempotency_key": str(uuid.uuid4()),
        })
        invalid = self.post("/api/wallets/owner/wallet/allocate/", {
            "major_account_id": str(self.account_a.pk), "amount": "-1.00",
            "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(insufficient.status_code, 409)
        self.assertEqual(invalid.status_code, 400)
        self.owner_wallet.refresh_from_db()
        self.wallet_a.refresh_from_db()
        self.assertEqual(self.owner_wallet.available_balance, Decimal("100.00"))
        self.assertEqual(self.wallet_a.available_balance, Decimal("20.00"))

    def test_reused_idempotency_key_does_not_move_funds_twice(self):
        self.authenticate(self.owner)
        key = str(uuid.uuid4())
        payload = {
            "major_account_id": str(self.account_a.pk), "amount": "10.00",
            "idempotency_key": key,
        }
        first = self.post("/api/wallets/owner/wallet/allocate/", payload)
        second = self.post("/api/wallets/owner/wallet/allocate/", payload)
        self.assertEqual(first.status_code, 201, first.data)
        self.assertEqual(second.status_code, 409)
        self.owner_wallet.refresh_from_db()
        self.wallet_a.refresh_from_db()
        self.assertEqual(self.owner_wallet.available_balance, Decimal("90.00"))
        self.assertEqual(self.wallet_a.available_balance, Decimal("30.00"))
        self.assertEqual(LedgerTransaction.objects.filter(idempotency_key=key).count(), 1)

    def test_owner_and_major_account_tokens_are_isolated(self):
        from rest_framework_simplejwt.tokens import RefreshToken

        owner_access = str(RefreshToken.for_user(self.owner).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {owner_access}")
        owner_on_major_account_api = self.client.get("/api/wallets/major-account/me/")
        self.assertEqual(owner_on_major_account_api.status_code, 401)

        credential = MajorAccountCredential(major_account=self.account_a, username="account-a-login")
        credential.set_password("StrongMajorAccountPass123!")
        credential.save()
        login = self.post("/api/tenants/major-account/login/", {
            "username": "account-a-login", "password": "StrongMajorAccountPass123!",
        })
        self.assertEqual(login.status_code, 200, login.data)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {login.data['access']}")
        major_account_on_owner_api = self.client.get("/api/wallets/owner/wallet/")
        self.assertEqual(major_account_on_owner_api.status_code, 401)

    def test_platform_cannot_bypass_owner_wallet_with_direct_allocation(self):
        self.authenticate(self.admin)
        response = self.post("/api/wallets/platform/allocate/", {
            "major_account_id": str(self.account_a.pk), "amount": "10.00",
            "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(response.status_code, 409)
        self.assertIn("Fund the Major Account Owner wallet first", response.data["detail"])
        self.reserve.refresh_from_db()
        self.wallet_a.refresh_from_db()
        self.assertEqual(self.reserve.available_balance, Decimal("500.00"))
        self.assertEqual(self.wallet_a.available_balance, Decimal("20.00"))

    def test_platform_funding_rejects_non_admin_owner(self):
        self.authenticate(self.owner)
        response = self.post("/api/wallets/platform/owners/fund/", {
            "owner_id": self.other_owner.pk, "amount": "10.00",
            "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(response.status_code, 403)

    def test_owner_ledger_shows_funding_allocations_and_own_account_transfers_only(self):
        self.authenticate(self.admin)
        funding = self.post("/api/wallets/platform/owners/fund/", {
            "owner_id": self.owner.pk, "amount": "15.00",
            "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(funding.status_code, 201, funding.data)

        self.authenticate(self.owner)
        allocation = self.post("/api/wallets/owner/wallet/allocate/", {
            "major_account_id": str(self.account_a.pk), "amount": "5.00",
            "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(allocation.status_code, 201, allocation.data)
        transfer = self.post("/api/wallets/owner/accounts/transfer/", {
            "source_major_account_id": str(self.account_a.pk),
            "destination_major_account_id": str(self.account_b.pk),
            "amount": "2.00", "idempotency_key": str(uuid.uuid4()),
        })
        self.assertEqual(transfer.status_code, 201, transfer.data)

        # A transaction entirely belonging to another owner must not appear.
        foreign_tx = LedgerTransaction.objects.create(
            idempotency_key=str(uuid.uuid4()),
            transaction_type=LedgerTransaction.TransactionType.ADJUSTMENT,
            description="Foreign owner adjustment",
            created_by=self.other_owner,
        )
        LedgerEntry.objects.create(transaction=foreign_tx, wallet=self.foreign_wallet,
                                    direction=LedgerEntry.Direction.CREDIT, amount=Decimal("1.00"))

        response = self.client.get("/api/wallets/owner/transactions/")
        self.assertEqual(response.status_code, 200, response.data)
        transactions = response.data["transactions"]
        types = {item["transaction_type"] for item in transactions}
        self.assertTrue({
            LedgerTransaction.TransactionType.OWNER_FUNDING,
            LedgerTransaction.TransactionType.OWNER_ALLOCATION,
            LedgerTransaction.TransactionType.OWNER_TRANSFER,
        }.issubset(types))
        self.assertNotIn(foreign_tx.transaction_type, {
            item["transaction_type"] for item in transactions
            if item["description"] == "Foreign owner adjustment"
        })
        self.assertNotIn("Foreign Account", str(transactions))
        transfer_row = next(item for item in transactions
                            if item["reference"] == transfer.data["reference"])
        self.assertEqual({entry["wallet_name"] for entry in transfer_row["entries"]},
                         {"Account A", "Account B"})
