"""
Virtual (simulated) players for the live bets list.

At the start of every round a group of virtual players "places" bets of
10 to 100, each with its own profile. Some cash out at their own target
multiplier, others ride the plane until it crashes and lose their stake.

Everything is display-only and server-side, so all screens agree:
  * no wallet, no ledger entry, no reserve, no jackpot is touched;
  * a bot's outcome is a pure function of its target and the round
    (see `outcome`), so nothing has to be written when the round runs.
"""

import math
import random
from decimal import ROUND_DOWN, Decimal

from django.conf import settings
from django.utils import timezone

from game.models import GameRound, VirtualBet

CENT = Decimal("0.01")

COUNT = 20
MIN_STAKE = 10
MAX_STAKE = 100
# Share of players who never cash out (they forget, or aim too high).
FORGETFUL_SHARE = 0.10
KEEP_ROUNDS = 100

# profile: (weight, stake range, cash-out target range, stake step)
PROFILES = {
    VirtualBet.Profile.CAUTIOUS: (0.35, (10, 40), (1.10, 2.00)),
    VirtualBet.Profile.BALANCED: (0.35, (10, 70), (1.50, 4.00)),
    VirtualBet.Profile.RISKY: (0.20, (20, 100), (3.00, 15.00)),
    VirtualBet.Profile.WHALE: (0.10, (70, 100), (1.30, 5.00)),
}

FIRST_NAMES = [
    "Wanjiku", "Otieno", "Achieng", "Kamau", "Njeri", "Mwangi", "Akinyi", "Kiprono", "Chebet", "Mutua",
    "Wafula", "Naliaka", "Barasa", "Atieno", "Kibet", "Jepkoech", "Odhiambo", "Wairimu", "Kimani", "Nyambura",
    "Omondi", "Zawadi", "Baraka", "Imani", "Juma", "Amina", "Hassan", "Fatma", "Ali", "Salma",
    "Brian", "Faith", "Kevin", "Mercy", "Dennis", "Grace", "Collins", "Lucy", "Victor", "Esther",
    "Tunde", "Ngozi", "Kofi", "Ama", "Sipho", "Thabo", "Amani", "Neema", "Sam", "Linda",
]
HANDLES = [
    "SkyHunter", "LuckyStar", "AceHigh", "NightOwl", "RocketMan", "CashKing", "SafariJet", "BigWin",
    "Falcon254", "PilotX", "HighFlyer", "CoolBreeze", "GoldRush", "TurboK", "Maverick", "Zenith",
    "SwiftWing", "Jackal", "Simba", "Cheetah", "Tembo", "Nyota", "Jua", "Radar", "Eagle",
]
COLORS = [
    "#f5b92a", "#2e8bff", "#ff4a1c", "#9b4dff", "#22d65a", "#00c9b7", "#ff65a3", "#a8d83e",
    "#ff8a1f", "#4dd0e1", "#e91e63", "#7e57c2", "#26a69a", "#ffca28", "#42a5f5", "#ef5350",
]


def enabled():
    return getattr(settings, "GAME_VIRTUAL_PLAYERS_ENABLED", True)


def labeled():
    """Whether clients show a "virtual" tag on these players (recommended)."""
    return getattr(settings, "GAME_VIRTUAL_PLAYERS_LABELED", True)


def _name(rng, used):
    """Generate a unique uppercase alphanumeric ID matching the original name length."""
    while True:
        style = rng.random()
        if style < 0.40:
            original = f"{rng.choice(FIRST_NAMES)}_{rng.choice('ABCDEFGHJKLMNPRSTW')}"
        elif style < 0.70:
            original = f"{rng.choice(FIRST_NAMES)}{rng.choice(['254', '7', '01', '88', '23', '', ''])}"
        else:
            original = f"{rng.choice(HANDLES)}{rng.choice(['', '', str(rng.randint(2, 99))])}"

        characters = [
            rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
            rng.choice("0123456789"),
        ]
        characters.extend(
            rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
            for _ in range(len(original) - 2)
        )
        rng.shuffle(characters)
        player_id = "".join(characters)

        if player_id not in used:
            used.add(player_id)
            return player_id


def _stake(rng, low, high):
    """Whole-number stakes in [low, high]; about 60% are round multiples of 5."""
    if rng.random() < 0.60:
        step = 5
        value = int(round(rng.uniform(low, high) / step)) * step
    else:
        value = rng.randint(low, high)
    return Decimal(max(MIN_STAKE, min(MAX_STAKE, value)))


def _target(rng, low, high):
    """Log-uniform, so low multipliers are far more common than high ones."""
    value = math.exp(rng.uniform(math.log(low), math.log(high)))
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_DOWN)


def generate(count=COUNT, rng=None):
    """Build `count` unsaved VirtualBet rows (a mix of profiles, stakes 10-100)."""
    rng = rng or random.Random()
    profiles = list(PROFILES)
    weights = [PROFILES[p][0] for p in profiles]
    used = set()
    bets = []

    for _ in range(count):
        profile = rng.choices(profiles, weights=weights)[0]
        _, (stake_low, stake_high), (target_low, target_high) = PROFILES[profile]
        name = _name(rng, used)

        bets.append(
            VirtualBet(
                display_name=name,
                avatar_color=rng.choice(COLORS),
                profile=profile,
                stake=_stake(rng, stake_low, stake_high),
                target_multiplier=(
                    None
                    if rng.random() < FORGETFUL_SHARE
                    else _target(rng, target_low, target_high)
                ),
                placed_offset_ms=rng.randint(0, 4200),
            )
        )

    return bets


def create_for_round(game_round, rng=None):
    """Called when a waiting round is created. Never raises into the engine."""
    if not enabled():
        return []

    try:
        bets = generate(rng=rng)
        for bet in bets:
            bet.game_round = game_round
        VirtualBet.objects.bulk_create(bets)

        VirtualBet.objects.filter(
            game_round__round_number__lt=game_round.round_number - KEEP_ROUNDS
        ).delete()
        return bets
    except Exception:  # a cosmetic feature must never stop a round from starting
        return []


# ---- what the clients see ---------------------------------------------------------

def is_visible(bet, game_round, now=None):
    """Bets appear one by one during the betting window; later phases show all."""
    if game_round.status != GameRound.Status.WAITING:
        return True

    from datetime import timedelta

    from game.services.round_service import BETTING_WINDOW_SECONDS

    now = now or timezone.now()
    opened_at = game_round.scheduled_start_at - timedelta(seconds=BETTING_WINDOW_SECONDS)
    return (now - opened_at).total_seconds() * 1000 >= bet.placed_offset_ms


def outcome(bet, game_round, current_multiplier):
    """
    (status, multiplier, payout) for one virtual bet.

    Same rule as a real bet: cashing out needs the multiplier to be BELOW the
    crash point, so a target at or above it loses the stake.
    """
    target = bet.target_multiplier
    final = game_round.final_multiplier
    finished = game_round.status in (
        GameRound.Status.CRASHED,
        GameRound.Status.COMPLETED,
    )

    if target is not None and final is not None and target < final:
        reached = finished or (
            game_round.status == GameRound.Status.RUNNING
            and current_multiplier is not None
            and current_multiplier >= target
        )
        if reached:
            payout = (bet.stake * target).quantize(CENT, rounding=ROUND_DOWN)
            return "CASHED_OUT", target, payout

    if finished:
        return "LOST", None, Decimal("0.00")

    return "PLACED", None, None
