from decimal import Decimal
import uuid
from rest_framework.test import APITestCase
from accounts.models import User
from tenants.models import MajorAccount, MajorAccountCredential, PlayerSlot
from wallets.models import Wallet, LedgerTransaction, LedgerEntry

class MajorAccountIdentityTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username="owner-login", password="OwnerPassword123!", role=User.Role.MAJOR_OWNER)
        self.account = MajorAccount.objects.create(name="Independent Account", owner=self.owner)
        self.credential = MajorAccountCredential.objects.create(major_account=self.account, username="independent-login")
        self.credential.set_password("AccountPassword123!")
        self.credential.save()
        Wallet.objects.create(owner=self.owner)
        Wallet.objects.create(major_account=self.account)

    def test_major_account_has_separate_login_and_scoped_token(self):
        login = self.client.post("/api/tenants/major-account/login/", {"username": "independent-login", "password": "AccountPassword123!"}, format="json")
        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.data["principal_type"], "MAJOR_ACCOUNT")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + login.data["access"])
        owner_wallet = self.client.get("/api/wallets/owner/wallet/")
        self.assertNotEqual(owner_wallet.status_code, 200)

    def test_owner_can_reset_major_account_password(self):
        old_login = self.client.post("/api/tenants/major-account/login/", {
            "username": "independent-login", "password": "AccountPassword123!",
        }, format="json")
        self.assertEqual(old_login.status_code, 200)
        old_access = old_login.data["access"]

        owner_login = self.client.post("/api/token/", {"username": "owner-login", "password": "OwnerPassword123!"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + owner_login.data["access"])
        response = self.client.put(
            f"/api/tenants/owner/major-accounts/{self.account.id}/credentials/",
            {"password": "NewAccountPassword123!"},
            format="json",
        )
        self.assertEqual(response.status_code, 200)
        updated = self.credential.__class__.objects.get(pk=self.credential.pk)
        self.assertTrue(updated.check_password("NewAccountPassword123!"))
        self.assertEqual(updated.token_version, self.credential.token_version + 1)

        # A token issued before the reset must no longer authenticate.
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + old_access)
        self.assertEqual(self.client.get("/api/wallets/major-account/me/").status_code, 401)
        new_login = self.client.post("/api/tenants/major-account/login/", {
            "username": "independent-login", "password": "NewAccountPassword123!",
        }, format="json")
        self.assertEqual(new_login.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + new_login.data["access"])
        self.assertEqual(self.client.get("/api/wallets/major-account/me/").status_code, 200)

    def test_owner_can_create_an_additional_major_account(self):
        owner_login = self.client.post("/api/token/", {"username": "owner-login", "password": "OwnerPassword123!"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + owner_login.data["access"])
        response = self.client.post("/api/tenants/owner/major-accounts/create/", {"name": "Second Account"}, format="json")
        self.assertEqual(response.status_code, 201)
        account = MajorAccount.objects.get(pk=response.data["id"])
        self.assertEqual(account.owner, self.owner)
        self.assertTrue(Wallet.objects.filter(major_account=account).exists())


    def test_major_account_dashboard_scopes_players_transfers_and_ledger(self):
        self.account_wallet = Wallet.objects.get(major_account=self.account)
        self.account_wallet.available_balance = "100.00"
        self.account_wallet.save(update_fields=["available_balance"])

        own_slot = PlayerSlot.objects.create(
            major_account=self.account,
            slot_number=1,
            status=PlayerSlot.Status.ACTIVE,
        )
        own_player_wallet = Wallet.objects.create(
            player_slot=own_slot,
            available_balance="5.00",
        )

        other_owner = User.objects.create_user(
            username="foreign-owner",
            password="ForeignPassword123!",
            role=User.Role.MAJOR_OWNER,
        )
        other_account = MajorAccount.objects.create(
            name="Foreign Account",
            owner=other_owner,
        )
        foreign_slot = PlayerSlot.objects.create(
            major_account=other_account,
            slot_number=1,
            status=PlayerSlot.Status.ACTIVE,
        )
        foreign_wallet = Wallet.objects.create(
            player_slot=foreign_slot,
            available_balance="900.00",
        )

        foreign_tx = LedgerTransaction.objects.create(
            idempotency_key="foreign-ledger-" + uuid.uuid4().hex,
            transaction_type=LedgerTransaction.TransactionType.ALLOCATION,
            description="Foreign account activity",
            created_by=other_owner,
        )
        LedgerEntry.objects.create(
            transaction=foreign_tx,
            wallet=foreign_wallet,
            direction=LedgerEntry.Direction.CREDIT,
            amount="900.00",
        )

        login = self.client.post(
            "/api/tenants/major-account/login/",
            {"username": "independent-login", "password": "AccountPassword123!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + login.data["access"])

        players = self.client.get("/api/wallets/major-account/players/")
        self.assertEqual(players.status_code, 200)
        self.assertEqual(
            [item["id"] for item in players.data["players"]],
            [str(own_slot.id)],
        )

        foreign_transfer = self.client.post(
            f"/api/wallets/major-account/players/{foreign_slot.id}/transfer/",
            {
                "direction": "CREDIT",
                "amount": "1.00",
                "idempotency_key": str(uuid.uuid4()),
            },
            format="json",
        )
        self.assertEqual(foreign_transfer.status_code, 404)

        transfer = self.client.post(
            f"/api/wallets/major-account/players/{own_slot.id}/transfer/",
            {
                "direction": "CREDIT",
                "amount": "25.00",
                "idempotency_key": str(uuid.uuid4()),
            },
            format="json",
        )
        self.assertEqual(transfer.status_code, 200)
        self.assertEqual(transfer.data["major_account_balance"], "75.00")
        self.assertEqual(transfer.data["player_balance"], "30.00")

        ledger = self.client.get("/api/wallets/major-account/transactions/")
        self.assertEqual(ledger.status_code, 200)
        self.assertEqual(len(ledger.data["transactions"]), 1)
        transaction = ledger.data["transactions"][0]
        self.assertEqual(transaction["description"], "Credit to Player 1")
        self.assertEqual(
            {entry["wallet_id"] for entry in transaction["entries"]},
            {str(self.account_wallet.id), str(own_player_wallet.id)},
        )
        self.assertNotIn(
            str(foreign_tx.id),
            {item["id"] for item in ledger.data["transactions"]},
        )

    def test_owner_token_cannot_access_major_account_self_dashboard(self):
        owner_login = self.client.post(
            "/api/token/",
            {"username": "owner-login", "password": "OwnerPassword123!"},
            format="json",
        )
        self.assertEqual(owner_login.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + owner_login.data["access"])
        response = self.client.get("/api/wallets/major-account/me/")
        self.assertEqual(response.status_code, 401)

    def test_owner_account_list_includes_only_owned_account_balances(self):
        self.account_wallet = Wallet.objects.get(major_account=self.account)
        self.account_wallet.available_balance = "125.50"
        self.account_wallet.save(update_fields=["available_balance"])
        other_owner = User.objects.create_user(username="other-owner", password="OtherPassword123!", role=User.Role.MAJOR_OWNER)
        other_account = MajorAccount.objects.create(name="Other Owner Account", owner=other_owner)
        Wallet.objects.create(major_account=other_account, available_balance="999.00")

        owner_login = self.client.post("/api/token/", {"username": "owner-login", "password": "OwnerPassword123!"}, format="json")
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + owner_login.data["access"])
        response = self.client.get("/api/tenants/owner/major-accounts/credentials/")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.data["accounts"]), 1)
        self.assertEqual(response.data["accounts"][0]["id"], str(self.account.id))
        self.assertEqual(response.data["accounts"][0]["wallet_balance"], "125.50")
        self.assertEqual(response.data["accounts"][0]["status"], self.account.status)

    def test_major_account_login_does_not_inherit_owner_password_change_flag(self):
        self.owner.must_change_password = True
        self.owner.save(update_fields=["must_change_password"])

        login = self.client.post(
            "/api/tenants/major-account/login/",
            {"username": "independent-login", "password": "AccountPassword123!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.client.credentials(
            HTTP_AUTHORIZATION="Bearer " + login.data["access"]
        )

        response = self.client.get("/api/wallets/major-account/me/")
        self.assertEqual(response.status_code, 200)

    def test_major_account_own_password_change_requirement_is_enforced(self):
        self.credential.must_change_password = True
        self.credential.save(update_fields=["must_change_password"])

        login = self.client.post(
            "/api/tenants/major-account/login/",
            {"username": "independent-login", "password": "AccountPassword123!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.client.credentials(
            HTTP_AUTHORIZATION="Bearer " + login.data["access"]
        )

        blocked = self.client.get("/api/wallets/major-account/me/")
        self.assertEqual(blocked.status_code, 403)

        # The authenticated Major Account principal can still complete its
        # own password change while ordinary dashboard access is restricted.
        changed = self.client.post(
            "/api/tenants/major-account/change-password/",
            {
                "current_password": "AccountPassword123!",
                "new_password": "ChangedAccountPassword456!",
            },
            format="json",
        )
        self.assertEqual(changed.status_code, 200)
        self.credential.refresh_from_db()
        self.assertFalse(self.credential.must_change_password)



class PlatformOwnerProvisioningTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="platform-admin-test",
            password="PlatformAdminPassword123!",
            role=User.Role.PLATFORM_ADMIN,
            is_staff=True,
        )
        login = self.client.post(
            "/api/token/",
            {"username": "platform-admin-test", "password": "PlatformAdminPassword123!"},
            format="json",
        )
        self.assertEqual(login.status_code, 200)
        self.client.credentials(HTTP_AUTHORIZATION="Bearer " + login.data["access"])

    def test_platform_admin_can_create_owner_without_creating_major_account(self):
        response = self.client.post(
            "/api/tenants/owners/",
            {"username": "standalone-owner", "email": "owner@example.com"},
            format="json",
        )
        self.assertEqual(response.status_code, 201)
        owner = User.objects.get(username="standalone-owner")
        self.assertEqual(owner.role, User.Role.MAJOR_OWNER)
        self.assertTrue(owner.must_change_password)
        self.assertTrue(owner.check_password(response.data["temporary_password"]))
        self.assertTrue(Wallet.objects.filter(owner=owner).exists())
        self.assertEqual(MajorAccount.objects.filter(owner=owner).count(), 0)

    def test_owner_directory_includes_owners_with_no_major_accounts(self):
        owner = User.objects.create_user(
            username="owner-without-major-account",
            password="OwnerPassword123!",
            role=User.Role.MAJOR_OWNER,
        )
        Wallet.objects.create(owner=owner)
        response = self.client.get("/api/tenants/owners/")
        self.assertEqual(response.status_code, 200)
        item = next(x for x in response.data["owners"] if x["id"] == owner.pk)
        self.assertEqual(item["major_account_count"], 0)

    def test_platform_admin_cannot_create_major_account_directly(self):
        response = self.client.post(
            "/api/tenants/major-accounts/",
            {"name": "Bypass Account", "username": "bypass-owner"},
            format="json",
        )
        self.assertEqual(response.status_code, 405)
        self.assertFalse(User.objects.filter(username="bypass-owner").exists())

    def test_platform_can_fund_owner_without_any_major_accounts(self):
        owner_response = self.client.post(
            "/api/tenants/owners/",
            {"username": "fundable-owner"},
            format="json",
        )
        self.assertEqual(owner_response.status_code, 201)
        owner = User.objects.get(username="fundable-owner")
        reserve = Wallet.objects.create(platform_reserve=True, available_balance="250.00")
        funding = self.client.post(
            "/api/wallets/platform/owners/fund/",
            {"owner_id": owner.pk, "amount": "125.00", "idempotency_key": str(uuid.uuid4())},
            format="json",
        )
        self.assertEqual(funding.status_code, 201)
        self.assertEqual(Wallet.objects.get(owner=owner).available_balance, Decimal("125.00"))
        reserve.refresh_from_db()
        self.assertEqual(reserve.available_balance, Decimal("125.00"))
        self.assertEqual(MajorAccount.objects.filter(owner=owner).count(), 0)
