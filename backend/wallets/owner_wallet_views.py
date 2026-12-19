from decimal import Decimal, InvalidOperation
from uuid import UUID
from django.db import transaction, IntegrityError
from django.db.models import Q, Prefetch
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from accounts.permissions import PasswordChangeComplete
from tenants.models import MajorAccount
from wallets.models import Wallet, LedgerTransaction, LedgerEntry

MAX_AMOUNT = Decimal("10000000000000000")

def amount_value(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float, Decimal)):
        return None
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount <= 0 or amount >= MAX_AMOUNT or amount != amount.quantize(Decimal("0.01")):
            return None
        return amount
    except (InvalidOperation, ValueError):
        return None

def request_key(request):
    try:
        return str(UUID(str(request.data.get("idempotency_key"))))
    except (ValueError, TypeError, AttributeError):
        return None

def transfer(source, destination, amount, key, actor, kind, description):
    wallets = {w.id: w for w in Wallet.objects.select_for_update().filter(
        id__in=[source.id, destination.id]).order_by("id")}
    source, destination = wallets[source.id], wallets[destination.id]
    if LedgerTransaction.objects.filter(idempotency_key=key).exists():
        return None, Response({"detail": "This request key has already been used."}, status=409)
    if source.available_balance < amount:
        return None, Response({"detail": "Insufficient available virtual credits."}, status=409)
    if destination.available_balance + amount >= MAX_AMOUNT:
        return None, Response({"detail": "Destination wallet balance limit exceeded."}, status=400)
    try:
        with transaction.atomic():
            tx = LedgerTransaction.objects.create(
                idempotency_key=key, transaction_type=kind,
                description=description[:255], created_by=actor,
            )
    except IntegrityError:
        return None, Response({"detail": "This request key has already been used."}, status=409)
    source.available_balance -= amount
    destination.available_balance += amount
    source.save(update_fields=["available_balance", "updated_at"])
    destination.save(update_fields=["available_balance", "updated_at"])
    LedgerEntry.objects.bulk_create([
        LedgerEntry(transaction=tx, wallet=source, direction=LedgerEntry.Direction.DEBIT, amount=amount),
        LedgerEntry(transaction=tx, wallet=destination, direction=LedgerEntry.Direction.CREDIT, amount=amount),
    ])
    return tx, None

class OwnerWalletView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]
    def get(self, request):
        if getattr(request.user, "role", None) != "MAJOR_OWNER":
            return Response({"detail": "Major Account owner access is required."}, status=403)
        wallet = Wallet.objects.filter(owner=request.user).first()
        if wallet is None:
            return Response({"detail": "Owner wallet is not provisioned."}, status=409)
        return Response({"available_balance": str(wallet.available_balance), "reserved_balance": str(wallet.reserved_balance)})

class OwnerMajorAccountTransferView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]
    def post(self, request):
        if getattr(request.user, "role", None) != "MAJOR_OWNER":
            return Response({"detail": "Major Account owner access is required."}, status=403)
        amount, key = amount_value(request.data.get("amount")), request_key(request)
        account_id = request.data.get("major_account_id")
        if amount is None or key is None:
            return Response({"detail": "A valid positive amount (2 decimals maximum) and UUID idempotency_key are required."}, status=400)
        with transaction.atomic():
            account = MajorAccount.objects.select_for_update().filter(pk=account_id, owner=request.user, status=MajorAccount.Status.ACTIVE).first()
            owner_wallet = Wallet.objects.select_for_update().filter(owner=request.user).first()
            account_wallet = Wallet.objects.select_for_update().filter(major_account=account).first() if account else None
            if account is None or owner_wallet is None or account_wallet is None:
                return Response({"detail": "Major Account or required wallet not found."}, status=404)
            tx, error = transfer(owner_wallet, account_wallet, amount, key, request.user, LedgerTransaction.TransactionType.OWNER_ALLOCATION, f"Owner allocation to {account.name}")
            if error: return error
        return Response({"detail": "Funds transferred to Major Account.", "reference": str(tx.reference), "amount": str(amount)}, status=201)

class OwnerBetweenAccountsTransferView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]
    def post(self, request):
        if getattr(request.user, "role", None) != "MAJOR_OWNER":
            return Response({"detail": "Major Account owner access is required."}, status=403)
        amount, key = amount_value(request.data.get("amount")), request_key(request)
        source_id, destination_id = request.data.get("source_major_account_id"), request.data.get("destination_major_account_id")
        try:
            source_id, destination_id = str(UUID(str(source_id))), str(UUID(str(destination_id)))
        except (ValueError, TypeError, AttributeError):
            return Response({"detail": "Valid source and destination Major Account IDs are required."}, status=400)
        if amount is None or key is None or source_id == destination_id:
            return Response({"detail": "Provide distinct Major Accounts, a positive amount and UUID idempotency_key."}, status=400)
        with transaction.atomic():
            accounts = list(MajorAccount.objects.select_for_update().filter(
                pk__in=[source_id, destination_id], owner=request.user, status=MajorAccount.Status.ACTIVE).order_by("id"))
            if len(accounts) != 2:
                return Response({"detail": "Both Major Accounts must belong to you and be active."}, status=404)
            by_id = {str(a.id): a for a in accounts}
            source = Wallet.objects.filter(major_account=by_id[str(source_id)]).first()
            destination = Wallet.objects.filter(major_account=by_id[str(destination_id)]).first()
            if source is None or destination is None:
                return Response({"detail": "A required wallet is missing."}, status=409)
            tx, error = transfer(source, destination, amount, key, request.user, LedgerTransaction.TransactionType.OWNER_TRANSFER, f"Owner transfer: {by_id[str(source_id)].name} to {by_id[str(destination_id)].name}")
            if error: return error
        return Response({"detail": "Funds transferred between your Major Accounts.", "reference": str(tx.reference), "amount": str(amount)}, status=201)

class PlatformOwnerFundingView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]
    def post(self, request):
        if getattr(request.user, "role", None) != "PLATFORM_ADMIN" or not request.user.is_staff:
            return Response({"detail": "Platform administrator access is required."}, status=403)
        amount, key = amount_value(request.data.get("amount")), request_key(request)
        owner_id = request.data.get("owner_id")
        if amount is None or key is None:
            return Response({"detail": "A valid positive amount and UUID idempotency_key are required."}, status=400)
        from accounts.models import User
        with transaction.atomic():
            owner = User.objects.filter(pk=owner_id, role=User.Role.MAJOR_OWNER, is_active=True).first()
            reserve = Wallet.objects.select_for_update().filter(platform_reserve=True).first()
            owner_wallet = Wallet.objects.select_for_update().filter(owner=owner).first() if owner else None
            if owner is None or reserve is None or owner_wallet is None:
                return Response({"detail": "Owner or required wallet not found."}, status=404)
            tx, error = transfer(reserve, owner_wallet, amount, key, request.user, LedgerTransaction.TransactionType.OWNER_FUNDING, f"Platform funding to owner {owner.username}")
            if error: return error
        return Response({"detail": "Owner wallet funded.", "reference": str(tx.reference), "amount": str(amount)}, status=201)

class OwnerLedgerView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        if getattr(request.user, "role", None) != "MAJOR_OWNER":
            return Response({"detail": "Major Account owner access is required."}, status=403)
        try:
            limit = int(request.query_params.get("limit", "50"))
        except (TypeError, ValueError):
            return Response({"detail": "limit must be a whole number."}, status=400)
        if limit < 1 or limit > 100:
            return Response({"detail": "limit must be between 1 and 100."}, status=400)

        scoped_entries = (
            LedgerEntry.objects.filter(
                Q(wallet__owner=request.user) |
                Q(wallet__major_account__owner=request.user) |
                Q(wallet__player_slot__major_account__owner=request.user)
            ).select_related("wallet__owner", "wallet__major_account", "wallet__player_slot", "wallet__player_slot__major_account")
        )
        transactions = (
            LedgerTransaction.objects.filter(entries__in=scoped_entries)
            .distinct().select_related("created_by")
            .prefetch_related(Prefetch("entries", queryset=scoped_entries, to_attr="owner_entries"))
            .order_by("-created_at")[:limit]
        )
        results = []
        for item in transactions:
            entries = []
            for entry in item.owner_entries:
                wallet = entry.wallet
                if wallet.owner_id:
                    wallet_name = "Owner wallet"
                elif wallet.major_account_id:
                    wallet_name = wallet.major_account.name
                elif wallet.player_slot_id:
                    wallet_name = f"{wallet.player_slot.major_account.name} - Player {wallet.player_slot.slot_number}"
                else:
                    continue
                entries.append({
                    "wallet_id": str(wallet.id),
                    "wallet_name": wallet_name,
                    "direction": entry.direction,
                    "amount": str(entry.amount),
                })
            results.append({
                "id": str(item.id),
                "reference": str(item.reference),
                "transaction_type": item.transaction_type,
                "description": item.description,
                "created_by": item.created_by.username,
                "created_at": item.created_at.isoformat(),
                "entries": entries,
            })
        return Response({"transactions": results})

