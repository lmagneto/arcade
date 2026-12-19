from decimal import Decimal
from django.db import IntegrityError, transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from accounts.permissions import PasswordChangeComplete
from tenants.models import MajorAccount, PlayerSlot
from wallets.models import Wallet, LedgerTransaction, LedgerEntry
from tenants.authentication import MajorAccountJWTAuthentication
from wallets.views import parse_positive_amount, validate_idempotency_key


class MajorAccountPrincipalView(APIView):
    authentication_classes = [MajorAccountJWTAuthentication]
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        account = request.auth.major_account
        wallet = Wallet.objects.filter(major_account=account).first()
        return Response({
            "id": str(account.id),
            "name": account.name,
            "status": account.status,
            "wallet_balance": str(wallet.available_balance if wallet else Decimal("0.00")),
        })


class MajorAccountPlayersView(APIView):
    authentication_classes = [MajorAccountJWTAuthentication]
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        account = request.auth.major_account
        slots = PlayerSlot.objects.filter(major_account=account).order_by("slot_number")
        players = []
        for slot in slots:
            wallet = Wallet.objects.filter(player_slot=slot).first()
            players.append({
                "id": str(slot.id),
                "slot_number": slot.slot_number,
                "display_name": slot.display_name or f"Player {slot.slot_number}",
                "status": slot.status,
                "wallet_balance": str(wallet.available_balance if wallet else Decimal("0.00")),
            })
        return Response({
            "major_account_id": str(account.id),
            "major_account_name": account.name,
            "account_status": account.status,
            "players": players,
        })


class MajorAccountPlayerTransferView(APIView):
    authentication_classes = [MajorAccountJWTAuthentication]
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request, player_slot_id):
        account = request.auth.major_account
        direction = request.data.get("direction")
        amount = parse_positive_amount(request.data.get("amount"))
        key = validate_idempotency_key(request.data.get("idempotency_key"))
        if direction not in ("CREDIT", "DEBIT") or amount is None or key is None:
            return Response({"detail": "Valid direction, positive amount and UUID idempotency_key are required."}, status=400)
        try:
            with transaction.atomic():
                slot = PlayerSlot.objects.select_for_update().filter(
                    pk=player_slot_id, major_account=account,
                    status=PlayerSlot.Status.ACTIVE,
                ).first()
                if slot is None:
                    return Response({"detail": "Active player slot not found."}, status=404)
                if LedgerTransaction.objects.filter(idempotency_key=key).exists():
                    return Response({"detail": "This request key has already been used."}, status=409)
                major_wallet_id = Wallet.objects.filter(
                    major_account=account
                ).values_list("id", flat=True).first()
                player_wallet_id = Wallet.objects.filter(
                    player_slot=slot
                ).values_list("id", flat=True).first()
                if major_wallet_id is None or player_wallet_id is None:
                    return Response({"detail": "A required wallet is missing."}, status=409)
                # Lock both wallet rows in a deterministic order to avoid
                # deadlocks with the Owner-side transfer workflow.
                locked_wallets = {
                    wallet.id: wallet
                    for wallet in Wallet.objects.select_for_update()
                    .filter(id__in=[major_wallet_id, player_wallet_id])
                    .order_by("id")
                }
                major_wallet = locked_wallets.get(major_wallet_id)
                player_wallet = locked_wallets.get(player_wallet_id)
                if major_wallet is None or player_wallet is None:
                    return Response({"detail": "A required wallet could not be locked."}, status=409)
                source, destination = (
                    (major_wallet, player_wallet) if direction == "CREDIT"
                    else (player_wallet, major_wallet)
                )
                if source.available_balance < amount:
                    return Response({"detail": "Insufficient available virtual credits."}, status=409)
                if destination.available_balance + amount > Decimal("9999999999999999.99"):
                    return Response({"detail": "Transfer would exceed the destination wallet maximum balance."}, status=409)
                tx = LedgerTransaction.objects.create(
                    idempotency_key=key,
                    transaction_type=LedgerTransaction.TransactionType.ALLOCATION if direction == "CREDIT" else LedgerTransaction.TransactionType.ADJUSTMENT,
                    description=f"{'Credit to' if direction == 'CREDIT' else 'Return from'} Player {slot.slot_number}",
                    created_by=request.user,
                )
                source.available_balance -= amount
                destination.available_balance += amount
                source.save(update_fields=["available_balance", "updated_at"])
                destination.save(update_fields=["available_balance", "updated_at"])
                LedgerEntry.objects.create(transaction=tx, wallet=source, direction=LedgerEntry.Direction.DEBIT, amount=amount)
                LedgerEntry.objects.create(transaction=tx, wallet=destination, direction=LedgerEntry.Direction.CREDIT, amount=amount)
                return Response({
                    "detail": "Virtual credit transfer completed.",
                    "reference": str(tx.reference),
                    "direction": direction,
                    "amount": str(amount),
                    "major_account_balance": str(major_wallet.available_balance),
                    "player_balance": str(player_wallet.available_balance),
                }, status=200)
        except IntegrityError:
            return Response({"detail": "The transfer could not be recorded. Check transaction history before retrying."}, status=409)


class MajorAccountLedgerView(APIView):
    authentication_classes = [MajorAccountJWTAuthentication]
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        account = request.auth.major_account
        entries = LedgerEntry.objects.filter(
            wallet__major_account=account
        ) | LedgerEntry.objects.filter(wallet__player_slot__major_account=account)
        transactions = LedgerTransaction.objects.filter(entries__in=entries).distinct().prefetch_related("entries__wallet").order_by("-created_at")[:50]
        result = []
        for tx in transactions:
            tx_entries = []
            for entry in tx.entries.all():
                wallet = entry.wallet
                if wallet.major_account_id == account.id:
                    label = account.name
                elif wallet.player_slot_id:
                    label = f"Player {wallet.player_slot.slot_number}"
                else:
                    continue
                tx_entries.append({
                    "wallet_id": str(wallet.id),
                    "wallet_name": label,
                    "direction": entry.direction,
                    "amount": str(entry.amount),
                })
            result.append({
                "id": str(tx.id), "reference": str(tx.reference),
                "transaction_type": tx.transaction_type,
                "description": tx.description,
                "created_by": tx.created_by.username,
                "created_at": tx.created_at.isoformat(),
                "entries": tx_entries,
            })
        return Response({"transactions": result})
