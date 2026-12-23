import uuid
from decimal import Decimal as D

from django.core.management import call_command
from rest_framework.test import APITestCase

from accounts.models import User
from game.models import GameRound, PlayerBet
from tenants.models import MajorAccount, OwnerAccount, PlayerSlot
from wallets.models import Wallet


class HierarchyTests(APITestCase):
    def setUp(self):
        self.admin = User.objects.create_user(
            username="plat", password="x", is_staff=True,
            role=User.Role.PLATFORM_ADMIN,
        )
        Wallet.objects.create(platform_reserve=True, available_balance=D("1000"))

    def post(self, user, url, **data):
        self.client.force_authenticate(user)
        return self.client.post(url, data, format="json")

    def money(self, user, url, amount, **data):
        return self.post(
            user, url, amount=amount, idempotency_key=str(uuid.uuid4()), **data
        )

    def make_owner(self, username):
        r = self.post(
            self.admin, "/api/tenants/owner-accounts/",
            name=username, username=username,
        )
        self.assertEqual(r.status_code, 201, r.data)
        user = User.objects.get(username=username)
        user.must_change_password = False
        user.save()
        return user

    def make_major(self, owner, username):
        r = self.post(
            owner, "/api/tenants/owner/major-accounts/",
            name=username, username=username,
        )
        self.assertEqual(r.status_code, 201, r.data)
        return MajorAccount.objects.get(id=r.data["account"]["id"])

    def balance(self, **kw):
        return Wallet.objects.get(**kw).available_balance

    def fund(self, owner, amount):
        return self.money(
            self.admin, "/api/wallets/platform/allocate/", amount,
            owner_account_id=str(owner.owner_account.id),
        )

    def test_full_chain_and_return(self):
        owner = self.make_owner("own")
        a = self.make_major(owner, "a")
        b = self.make_major(owner, "b")
        self.assertEqual(a.owner.role, User.Role.MAJOR_OWNER)
        self.assertEqual(self.fund(owner, "500").status_code, 201)
        r = self.money(owner, "/api/wallets/owner/fund/", "300",
                       major_account_id=str(a.id))
        self.assertEqual(r.status_code, 201, r.data)
        r = self.money(owner, "/api/wallets/owner/transfer/", "100",
                       source_account_id=str(a.id),
                       destination_account_id=str(b.id))
        self.assertEqual(r.status_code, 201, r.data)

        major_user = a.owner
        major_user.must_change_password = False
        major_user.save()
        r = self.money(major_user, f"/api/wallets/major-accounts/{a.id}/return/", "50")
        self.assertEqual(r.status_code, 201, r.data)

        self.assertEqual(self.balance(platform_reserve=True), D("500"))
        self.assertEqual(self.balance(owner_account__user=owner), D("250"))
        self.assertEqual(self.balance(major_account=a), D("150"))
        self.assertEqual(self.balance(major_account=b), D("100"))

        self.client.force_authenticate(owner)
        r = self.client.get("/api/wallets/owner/transactions/")
        self.assertEqual(len(r.data["transactions"]), 4)
        self.client.force_authenticate(self.admin)
        r = self.client.get("/api/wallets/platform/transactions/")
        self.assertEqual(r.status_code, 200)

    def test_boundaries(self):
        one, two = self.make_owner("one"), self.make_owner("two")
        a, z = self.make_major(one, "a"), self.make_major(two, "z")
        self.fund(one, "100")
        r = self.money(one, "/api/wallets/owner/fund/", "10",
                       major_account_id=str(z.id))
        self.assertEqual(r.status_code, 404)
        self.money(one, "/api/wallets/owner/fund/", "10", major_account_id=str(a.id))
        r = self.money(one, "/api/wallets/owner/transfer/", "5",
                       source_account_id=str(a.id), destination_account_id=str(z.id))
        self.assertEqual(r.status_code, 404)
        r = self.money(one, "/api/wallets/owner/transfer/", "5",
                       source_account_id=str(a.id), destination_account_id=str(a.id))
        self.assertEqual(r.status_code, 400)
        r = self.money(one, "/api/wallets/owner/fund/", "91",
                       major_account_id=str(a.id))
        self.assertEqual(r.status_code, 409)
        r = self.post(one, f"/api/tenants/owner/major-accounts/{z.id}/reset-password/")
        self.assertEqual(r.status_code, 404)
        # Platform no longer creates or funds major accounts.
        r = self.post(self.admin, "/api/tenants/major-accounts/", name="n", username="n")
        self.assertEqual(r.status_code, 405)
        r = self.money(self.admin, "/api/wallets/platform/allocate/", "5",
                       major_account_id=str(a.id))
        self.assertEqual(r.status_code, 400)
        # Major logins cannot act as owners.
        a.owner.must_change_password = False
        r = self.money(a.owner, "/api/wallets/owner/fund/", "1",
                       major_account_id=str(a.id))
        self.assertEqual(r.status_code, 403)
        # Suspended owner accounts are locked out.
        OwnerAccount.objects.filter(user=one).update(status="SUSPENDED")
        r = self.money(one, "/api/wallets/owner/fund/", "1", major_account_id=str(a.id))
        self.assertEqual(r.status_code, 403)

    def test_reused_key_moves_nothing_twice(self):
        owner = self.make_owner("own")
        body = dict(amount="10", idempotency_key=str(uuid.uuid4()),
                    owner_account_id=str(owner.owner_account.id))
        url = "/api/wallets/platform/allocate/"
        self.assertEqual(self.post(self.admin, url, **body).status_code, 201)
        self.assertEqual(self.post(self.admin, url, **body).status_code, 409)
        self.assertEqual(self.balance(owner_account__user=owner), D("10"))

    def test_assign_existing_accounts(self):
        owner = self.make_owner("own")
        user = User.objects.create_user(username="old", password="x")
        old = MajorAccount.objects.create(name="old", owner=user)
        call_command("assign_owner_account", "own", "--all", verbosity=0)
        old.refresh_from_db()
        self.assertEqual(old.owner_account.user, owner)

    def test_owner_password_and_status(self):
        owner, other = self.make_owner("own"), self.make_owner("other")
        a = self.make_major(owner, "a")
        base = f"/api/tenants/owner/major-accounts/{a.id}"

        r = self.post(owner, f"{base}/reset-password/", new_password="123")
        self.assertEqual(r.status_code, 400)
        r = self.post(owner, f"{base}/reset-password/",
                      new_password="Chosen-Pass-9431!")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertNotIn("temporary_password", r.data)
        a.owner.refresh_from_db()
        self.assertTrue(a.owner.check_password("Chosen-Pass-9431!"))
        self.assertTrue(a.owner.must_change_password)

        r = self.post(other, f"{base}/status/", status="SUSPENDED")
        self.assertEqual(r.status_code, 404)
        self.fund(owner, "50")
        for value, expected in (("SUSPENDED", 409), ("ACTIVE", 201)):
            r = self.post(owner, f"{base}/status/", status=value)
            self.assertEqual(r.status_code, 200, r.data)
            r = self.money(owner, "/api/wallets/owner/fund/", "5",
                           major_account_id=str(a.id))
            self.assertEqual(r.status_code, expected, r.data)

    def test_cannot_deactivate_with_a_bet_in_play(self):
        owner = self.make_owner("own")
        a = self.make_major(owner, "a")
        slot = PlayerSlot.objects.create(major_account=a, slot_number=1)
        game_round = GameRound.objects.create(
            round_number=1, final_multiplier=D("2.00")
        )
        PlayerBet.objects.create(
            game_round=game_round, player_slot=slot,
            major_account=a, stake=D("10"),
        )
        r = self.post(
            owner, f"/api/tenants/owner/major-accounts/{a.id}/status/",
            status="SUSPENDED",
        )
        self.assertEqual(r.status_code, 409, r.data)
