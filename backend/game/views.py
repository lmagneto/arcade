
import logging
from datetime import timedelta

import requests
from django.conf import settings
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from devices.authentication import DeviceCredentialAuthentication
from game.models import GameEngineHeartbeat, GameRound
from game.services.round_service import get_display_multiplier

logger = logging.getLogger(__name__)


class CurrentGameRoundView(APIView):
    authentication_classes = [DeviceCredentialAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        game_round = (
            GameRound.objects
            .order_by("-round_number")
            .first()
        )

        if game_round is None:
            return Response({
                "round": None,
                "detail": "No game round has been created yet.",
            })

        now = timezone.now()
        multiplier = get_display_multiplier(game_round)

        # Reveal the final result only after the round has crashed.
        reveal_final = game_round.status in (
            GameRound.Status.CRASHED,
            GameRound.Status.COMPLETED,
        )

        return Response({
            "round": {
                "id": str(game_round.id),
                "round_number": game_round.round_number,
                "status": game_round.status,
                "scheduled_start_at": (
                    game_round.scheduled_start_at.isoformat()
                    if game_round.scheduled_start_at else None
                ),
                "server_time": now.isoformat(),
                "seconds_until_start": (
                    max(0.0, (game_round.scheduled_start_at - now).total_seconds())
                    if game_round.status == GameRound.Status.WAITING
                    and game_round.scheduled_start_at
                    else 0.0
                ),
                "started_at": (
                    game_round.started_at.isoformat()
                    if game_round.started_at else None
                ),
                "crashed_at": (
                    game_round.crashed_at.isoformat()
                    if game_round.crashed_at else None
                ),
                "display_multiplier": (
                    str(multiplier)
                    if multiplier is not None else None
                ),
                "final_multiplier": (
                    str(game_round.final_multiplier)
                    if reveal_final
                    and game_round.final_multiplier is not None
                    else None
                ),
            }
        })


class GameEngineHealthView(APIView):
    authentication_classes = [DeviceCredentialAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        heartbeat = GameEngineHeartbeat.objects.filter(pk=1).first()
        if self.heartbeat_is_fresh(heartbeat):
            return self.healthy_response(heartbeat)

        engine_url = settings.GAME_ENGINE_URL
        if not engine_url:
            return Response(
                {
                    "healthy": False,
                    "status": "UNAVAILABLE",
                    "detail": "The game engine service URL is not configured.",
                },
                status=503,
            )

        try:
            readiness = requests.get(
                f"{engine_url}/ready/",
                timeout=3,
            )
        except requests.RequestException:
            logger.warning(
                "Could not reach the game engine readiness endpoint.",
                exc_info=True,
            )
            status = "UNAVAILABLE"
            detail = "Unable to reach the game engine service."
        else:
            if readiness.status_code in (200, 503):
                status = "STARTING"
                detail = "The game engine is waking up; check again shortly."
            else:
                status = "UNAVAILABLE"
                detail = (
                    "The game engine readiness endpoint returned "
                    f"HTTP {readiness.status_code}."
                )

        heartbeat = GameEngineHeartbeat.objects.filter(pk=1).first()
        if self.heartbeat_is_fresh(heartbeat):
            return self.healthy_response(heartbeat)

        return Response(
            {
                "healthy": False,
                "status": status,
                "detail": detail,
                "last_heartbeat_at": (
                    heartbeat.last_heartbeat_at.isoformat()
                    if heartbeat is not None else None
                ),
            },
            status=503,
        )

    @staticmethod
    def heartbeat_is_fresh(heartbeat):
        if (
            heartbeat is None
            or not heartbeat.is_running
            or timezone.now() - heartbeat.last_heartbeat_at
            > timedelta(seconds=10)
        ):
            return False
        return True

    @staticmethod
    def healthy_response(heartbeat):
        return Response({
            "healthy": True,
            "status": "RUNNING",
            "last_heartbeat_at": heartbeat.last_heartbeat_at.isoformat(),
        })


# ---------------------------------------------------------------------------
# Betting
# ---------------------------------------------------------------------------

from django.db import IntegrityError

from game.models import PlayerBet
from game.services.bet_service import BetError, cash_out, place_bet
from wallets.models import Wallet
from wallets.views import parse_positive_amount


def serialize_bet(bet):
    return {
        "id": str(bet.id),
        "round_id": str(bet.game_round_id),
        "round_number": bet.game_round.round_number,
        "slot_number": bet.player_slot.slot_number,
        "stake": str(bet.stake),
        "status": bet.status,
        "cashout_multiplier": (
            str(bet.cashout_multiplier)
            if bet.cashout_multiplier is not None else None
        ),
        "payout": str(bet.payout) if bet.payout is not None else None,
        "payout_capped": bet.payout_capped,
    }


def balances_for(bet):
    """Wallet balances after an action, so the client never has to guess."""
    player_wallet = Wallet.objects.get(player_slot_id=bet.player_slot_id)
    major_wallet = Wallet.objects.get(major_account_id=bet.major_account_id)
    reserve_wallet = Wallet.objects.filter(platform_reserve=True).first()
    return {
        "player_balance": str(player_wallet.available_balance),
        "major_account_balance": str(major_wallet.available_balance),
        "platform_reserve_balance": str(
            reserve_wallet.available_balance if reserve_wallet else "0.00"
        ),
    }


def parse_slot_number(raw):
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None
    return raw if 1 <= raw <= 8 else None


class PlaceBetView(APIView):
    """Place a bet for a player slot on the round that is waiting to start."""

    authentication_classes = [DeviceCredentialAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        slot_number = parse_slot_number(request.data.get("slot_number"))
        amount = parse_positive_amount(request.data.get("amount"))

        if slot_number is None:
            return Response(
                {"detail": "slot_number must be an integer from 1 to 8."},
                status=400,
            )

        if amount is None:
            return Response(
                {
                    "detail": (
                        "amount must be positive, with at most "
                        "2 decimal places."
                    )
                },
                status=400,
            )

        # The account always comes from the authenticated installation.
        installation = request.auth

        try:
            bet = place_bet(
                major_account_id=installation.major_account_id,
                slot_number=slot_number,
                stake=amount,
            )
        except BetError as exc:
            return Response({"detail": exc.detail}, status=exc.status)
        except IntegrityError:
            return Response(
                {"detail": "This player already has a bet in this round."},
                status=409,
            )

        return Response(
            {"bet": serialize_bet(bet), **balances_for(bet)},
            status=201,
        )


class CashOutBetView(APIView):
    """Exit the running round. The server decides the multiplier."""

    authentication_classes = [DeviceCredentialAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        slot_number = parse_slot_number(request.data.get("slot_number"))

        if slot_number is None:
            return Response(
                {"detail": "slot_number must be an integer from 1 to 8."},
                status=400,
            )

        installation = request.auth

        try:
            bet = cash_out(
                major_account_id=installation.major_account_id,
                slot_number=slot_number,
            )
        except BetError as exc:
            return Response({"detail": exc.detail}, status=exc.status)

        return Response(
            {"bet": serialize_bet(bet), **balances_for(bet)},
            status=200,
        )


class CurrentBetsView(APIView):
    """
    Bets of this installation's major account for the latest round and
    the one before it (so a result stays visible after the next round starts).
    """

    authentication_classes = [DeviceCredentialAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        installation = request.auth

        latest = GameRound.objects.order_by("-round_number").first()

        if latest is None:
            return Response({"bets": []})

        bets = (
            PlayerBet.objects
            .select_related("game_round", "player_slot")
            .filter(
                major_account_id=installation.major_account_id,
                game_round__round_number__gte=latest.round_number - 1,
            )
            .order_by("game_round__round_number", "player_slot__slot_number")
        )

        return Response({"bets": [serialize_bet(bet) for bet in bets]})


# ---------------------------------------------------------------------------
# Jackpots
# ---------------------------------------------------------------------------

from game.models import Jackpot


class JackpotListView(APIView):
    """Active jackpots for the game client's jackpot bar."""

    authentication_classes = [DeviceCredentialAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        jackpots = Jackpot.objects.filter(is_active=True).order_by(
            "sort_order", "code"
        )

        return Response(
            {
                "jackpots": [
                    {
                        "id": jackpot.code,
                        "label": jackpot.label,
                        "amount": str(jackpot.amount),
                        "color": jackpot.color,
                        "icon": jackpot.icon,
                    }
                    for jackpot in jackpots
                ]
            }
        )


class VirtualBetsView(APIView):
    """
    Simulated players' bets for the latest round, for the live bets list.

    Display only: virtual players have no wallet and never move credits.
    Outcomes are derived from the round (same cash-out rule as real bets).
    """

    authentication_classes = [DeviceCredentialAuthentication]
    permission_classes = [IsAuthenticated]

    def get(self, request):
        import random

        from game.models import VirtualBet
        from game.services import virtual_players

        game_round = GameRound.objects.order_by("-round_number").first()

        if game_round is None or not virtual_players.enabled():
            return Response({"round_id": None, "bets": [], "virtual_label": virtual_players.labeled()})

        now = timezone.now()
        current = (
            get_display_multiplier(game_round)
            if game_round.status == GameRound.Status.RUNNING
            else None
        )

        all_round_bets = list(
            VirtualBet.objects.filter(game_round=game_round).order_by("id")
        )

        if all_round_bets:
            display_rng = random.Random(str(game_round.id))
            display_count = display_rng.randint(
                min(3, len(all_round_bets)),
                min(20, len(all_round_bets)),
            )
            selected_bets = display_rng.sample(all_round_bets, display_count)
            selected_bets.sort(key=lambda bet: (-bet.stake, bet.display_name))
        else:
            selected_bets = []

        # Generate stable display IDs for this round. Every client receives
        # the same IDs, and IDs are unique within the selected round list.
        id_rng = random.Random(f"{game_round.id}:virtual-display-ids")
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
        display_ids = {}

        for bet in selected_bets:
            while True:
                length = id_rng.randint(4, 8)
                characters = [
                    id_rng.choice("ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
                    id_rng.choice("0123456789"),
                ]
                characters.extend(
                    id_rng.choice(alphabet) for _ in range(length - 2)
                )
                id_rng.shuffle(characters)
                display_id = "".join(characters)
                if display_id not in display_ids.values():
                    display_ids[bet.id] = display_id
                    break

        bets = []
        for bet in selected_bets:
            if not virtual_players.is_visible(bet, game_round, now):
                continue

            status, multiplier, payout = virtual_players.outcome(bet, game_round, current)
            display_id = display_ids[bet.id]
            bets.append(
                {
                    "id": str(bet.id),
                    "name": display_id,
                    "display_id": display_id,
                    "avatar_color": bet.avatar_color,
                    "profile": bet.profile,
                    "stake": str(bet.stake),
                    "status": status,
                    "multiplier": str(multiplier) if multiplier is not None else None,
                    "payout": str(payout) if payout is not None else None,
                    "virtual": True,
                }
            )

        return Response(
            {
                "round_id": str(game_round.id),
                "round_number": game_round.round_number,
                "status": game_round.status,
                "virtual_label": virtual_players.labeled(),
                "bets": bets,
            }
        )
