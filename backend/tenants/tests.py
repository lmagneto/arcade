from rest_framework.test import APITestCase
from accounts.models import User
from tenants.models import MajorAccount, MajorAccountCredential
from wallets.models import Wallet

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
