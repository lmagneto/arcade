import hashlib
import random
import uuid
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User
from devices.models import DeviceInstallation
from game.models import GameRound, VirtualBet
from game.services import virtual_players as vp
from game.services.round_service import (
    create_waiting_round,
    crash_round,
    generate_crash_multiplier,
    start_round,
)
from tenants.models import MajorAccount
from wallets.models import LedgerTransaction, Wallet

D = Decimal


class GenerationTests(TestCase):
    def test_twenty_players_with_stakes_between_10_and_100(self):
        for seed in range(50):
            bets = vp.generate(rng=random.Random(seed))
            self.assertEqual(len(bets), 20)
            for bet in bets:
                self.assertGreaterEqual(bet.stake, D("10"))
                self.assertLessEqual(bet.stake, D("100"))
                self.assertEqual(bet.stake, bet.stake.to_integral_value())

    def test_profiles_names_and_colours_are_varied(self):
        profiles, names = set(), set()
        for seed in range(30):
            round_bets = vp.generate(rng=random.Random(seed))
            self.assertEqual(len({b.display_name for b in round_bets}), 20, "unique within a round")
            profiles |= {b.profile for b in round_bets}
            names |= {b.display_name for b in round_bets}
        self.assertEqual(profiles, set(VirtualBet.Profile.values))
        self.assertGreater(len(names), 150)

    def test_targets_follow_each_profile(self):
        for seed in range(60):
            for bet in vp.generate(rng=random.Random(seed)):
                if bet.target_multiplier is None:
                    continue
                _, _, (low, high) = vp.PROFILES[bet.profile]
                self.assertGreaterEqual(bet.target_multiplier, D(str(low)) - D("0.01"))
                self.assertLessEqual(bet.target_multiplier, D(str(high)))

    def test_some_never_cash_out(self):
        rng = random.Random(1)
        never = sum(b.target_multiplier is None for _ in range(100) for b in vp.generate(rng=rng))
        self.assertTrue(100 < never < 320, never)  # about 10% of 2000


def fake_round(final, status=GameRound.Status.RUNNING):
    return GameRound(status=status, final_multiplier=D(final))


def bet(target, stake="50"):
    return VirtualBet(stake=D(stake), target_multiplier=None if target is None else D(target))


class OutcomeTests(TestCase):
    def test_cashes_out_when_the_multiplier_reaches_its_target(self):
        r = fake_round("5.00")
        self.assertEqual(vp.outcome(bet("2.00"), r, D("1.50"))[0], "PLACED")
        self.assertEqual(vp.outcome(bet("2.00"), r, D("2.00")), ("CASHED_OUT", D("2.00"), D("100.00")))
        self.assertEqual(vp.outcome(bet("2.35", "45"), r, D("3.0"))[2], D("105.75"))

    def test_a_target_at_or_above_the_crash_point_loses_the_stake(self):
        for target in ("3.00", "3.50"):
            running = vp.outcome(bet(target), fake_round("3.00"), D("2.99"))
            self.assertEqual(running[0], "PLACED")
            done = vp.outcome(bet(target), fake_round("3.00", GameRound.Status.CRASHED), None)
            self.assertEqual(done, ("LOST", None, D("0.00")))

    def test_never_cashing_out_loses_when_the_round_ends(self):
        done = vp.outcome(bet(None), fake_round("2.00", GameRound.Status.CRASHED), None)
        self.assertEqual(done[0], "LOST")
        self.assertEqual(vp.outcome(bet(None), fake_round("2.00"), D("1.5"))[0], "PLACED")

    def test_after_the_crash_everyone_below_it_is_cashed_out(self):
        done = vp.outcome(bet("1.40"), fake_round("2.00", GameRound.Status.COMPLETED), None)
        self.assertEqual(done[0], "CASHED_OUT")

    def test_instant_crash_at_1_00_makes_everybody_lose(self):
        r = fake_round("1.00", GameRound.Status.CRASHED)
        self.assertEqual(vp.outcome(bet("1.10"), r, None)[0], "LOST")

    def test_realistic_mix_of_winners_and_losers_over_many_rounds(self):
        rng = random.Random(7)
        cashed = lost = 0
        for _ in range(600):
            r = fake_round(str(generate_crash_multiplier()), GameRound.Status.CRASHED)
            for b in vp.generate(rng=rng):
                status = vp.outcome(b, r, None)[0]
                cashed += status == "CASHED_OUT"
                lost += status == "LOST"
        share = cashed / (cashed + lost)
        self.assertTrue(0.30 < share < 0.65, share)


class RoundIntegrationTests(TestCase):
    def setUp(self):
        owner = User.objects.create_user(username="vp-owner", password="TestOnlyPassword123!", role=User.Role.MAJOR_OWNER)
        account = MajorAccount.objects.create(name="VP Arcade", owner=owner)
        credential = "vp-test-credential"
        DeviceInstallation.objects.create(
            major_account=account,
            installation_id=uuid.uuid4(),
            credential_hash=hashlib.sha256(credential.encode()).hexdigest(),
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"Device {credential}")

    def api(self):
        return self.client.get("/api/game/virtual-bets/").data

    def test_each_new_round_gets_twenty_virtual_bets(self):
        first = create_waiting_round()
        second = create_waiting_round()
        self.assertEqual(VirtualBet.objects.filter(game_round=first).count(), 20)
        self.assertEqual(VirtualBet.objects.filter(game_round=second).count(), 20)

    def test_bets_appear_one_by_one_during_the_betting_window(self):
        game_round = create_waiting_round()
        VirtualBet.objects.filter(game_round=game_round).update(placed_offset_ms=0)
        VirtualBet.objects.filter(game_round=game_round, display_name__lt="M").update(placed_offset_ms=4500)
        # Just opened: only the offset-0 bets are visible.
        GameRound.objects.filter(pk=game_round.pk).update(
            scheduled_start_at=timezone.now() + timedelta(seconds=4.9)
        )
        early = len(self.api()["bets"])
        GameRound.objects.filter(pk=game_round.pk).update(
            scheduled_start_at=timezone.now() + timedelta(seconds=0.2)
        )
        late = len(self.api()["bets"])
        self.assertLess(early, 20)
        self.assertEqual(late, 20)

    def test_api_shape_and_label_flag(self):
        create_waiting_round()
        VirtualBet.objects.update(placed_offset_ms=0)
        GameRound.objects.update(scheduled_start_at=timezone.now() + timedelta(seconds=0.1))
        data = self.api()
        self.assertTrue(data["virtual_label"])
        item = data["bets"][0]
        self.assertEqual(
            set(item),
            {"id", "name", "avatar_color", "profile", "stake", "status", "multiplier", "payout", "virtual"},
        )
        self.assertTrue(item["virtual"])
        self.assertEqual(item["status"], "PLACED")
        stakes = [D(b["stake"]) for b in data["bets"]]
        self.assertEqual(stakes, sorted(stakes, reverse=True))

    @override_settings(GAME_VIRTUAL_PLAYERS_LABELED=False)
    def test_label_can_be_turned_off_in_settings(self):
        create_waiting_round()
        self.assertFalse(self.api()["virtual_label"])

    def test_running_round_cashes_bots_out_as_the_multiplier_passes_their_targets(self):
        game_round = create_waiting_round()
        GameRound.objects.filter(pk=game_round.pk).update(final_multiplier=D("50.00"))
        VirtualBet.objects.filter(game_round=game_round).update(target_multiplier=D("1.00"))
        VirtualBet.objects.filter(game_round=game_round, display_name__gt="M").update(target_multiplier=D("40.00"))
        start_round(game_round.id)
        GameRound.objects.filter(pk=game_round.pk).update(started_at=timezone.now() - timedelta(seconds=10))
        statuses = {b["status"] for b in self.api()["bets"]}
        self.assertEqual(statuses, {"CASHED_OUT", "PLACED"})

    def test_after_the_crash_bots_are_settled_consistently(self):
        game_round = create_waiting_round()
        GameRound.objects.filter(pk=game_round.pk).update(final_multiplier=D("2.00"))
        VirtualBet.objects.filter(game_round=game_round).update(target_multiplier=D("1.50"))
        VirtualBet.objects.filter(game_round=game_round, display_name__lt="K").update(target_multiplier=D("2.50"))
        start_round(game_round.id)
        crash_round(game_round.id)
        for b in self.api()["bets"]:
            self.assertIn(b["status"], ("CASHED_OUT", "LOST"))
            if b["status"] == "CASHED_OUT":
                self.assertEqual(D(b["multiplier"]), D("1.50"))
                self.assertEqual(D(b["payout"]), (D(b["stake"]) * D("1.50")).quantize(D("0.01")))
            else:
                self.assertIsNone(b["multiplier"])

    def test_virtual_players_never_touch_wallets_or_the_ledger(self):
        Wallet.objects.create(platform_reserve=True, available_balance=D("1000.00"))
        before = list(Wallet.objects.values_list("id", "available_balance", "reserved_balance"))
        game_round = create_waiting_round()
        start_round(game_round.id)
        crash_round(game_round.id)
        self.api()
        self.assertEqual(list(Wallet.objects.values_list("id", "available_balance", "reserved_balance")), before)
        self.assertEqual(LedgerTransaction.objects.count(), 0)

    @override_settings(GAME_VIRTUAL_PLAYERS_ENABLED=False)
    def test_can_be_switched_off(self):
        game_round = create_waiting_round()
        self.assertEqual(VirtualBet.objects.filter(game_round=game_round).count(), 0)
        self.assertEqual(self.api()["bets"], [])

    def test_old_rounds_are_pruned_and_requires_credential(self):
        for _ in range(vp.KEEP_ROUNDS + 5):
            create_waiting_round()
        self.assertLessEqual(
            VirtualBet.objects.values("game_round").distinct().count(), vp.KEEP_ROUNDS + 2
        )
        self.assertIn(APIClient().get("/api/game/virtual-bets/").status_code, (401, 403))
