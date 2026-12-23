
from decimal import Decimal, InvalidOperation
from uuid import UUID

from django.db import IntegrityError, transaction
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from accounts.permissions import PasswordChangeComplete

from tenants.models import MajorAccount, OwnerAccount, PlayerSlot
from tenants.views import active_owner_account
from wallets.services import TransferError, transfer_credits
from wallets.models import Wallet, LedgerTransaction, LedgerEntry
from django.db.models import Q, Prefetch

def is_major_owner(user):
    return (
        user.is_authenticated
        and getattr(user, "role", None) == "MAJOR_OWNER"
    )


def is_platform_admin(user):
    return (
        user.is_authenticated
        and user.is_staff
        and getattr(user, "role", None) == "PLATFORM_ADMIN"
    )


def parse_positive_amount(raw_amount):
    if (
        not isinstance(raw_amount, (str, int, float, Decimal))
        or isinstance(raw_amount, bool)
    ):
        return None

    try:
        amount = Decimal(str(raw_amount))
    except (InvalidOperation, ValueError):
        return None

    if not amount.is_finite():
        return None

    if amount <= 0 or amount >= Decimal("10000000000000000"):
        return None

    try:
        if amount != amount.quantize(Decimal("0.01")):
            return None
    except InvalidOperation:
        return None

    return amount


def validate_idempotency_key(raw_key):
    if (
        not isinstance(raw_key, str)
        or not raw_key.strip()
        or len(raw_key.strip()) > 100
    ):
        return None

    key = raw_key.strip()

    try:
        UUID(key)
    except (ValueError, AttributeError):
        return None

    return key


class MajorAccountListView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        if not is_major_owner(request.user):
            return Response(
                {"detail": "Major account owner access is required."},
                status=403,
            )

        accounts = MajorAccount.objects.filter(
            owner=request.user
        ).order_by("name")

        results = []

        for account in accounts:
            wallet = Wallet.objects.filter(
                major_account=account
            ).first()

            results.append({
                "id": str(account.id),
                "name": account.name,
                "status": account.status,
                "wallet_balance": str(
                    wallet.available_balance
                    if wallet else Decimal("0.00")
                ),
            })

        return Response({"accounts": results})


class PlayerSlotListView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request, major_account_id):
        if not is_major_owner(request.user):
            return Response(
                {"detail": "Major account owner access is required."},
                status=403,
            )

        account = MajorAccount.objects.filter(
            id=major_account_id,
            owner=request.user,
        ).first()

        if account is None:
            return Response(
                {"detail": "Major account not found."},
                status=404,
            )

        slots = PlayerSlot.objects.filter(
            major_account=account
        ).order_by("slot_number")

        results = []

        for slot in slots:
            wallet = Wallet.objects.filter(
                player_slot=slot
            ).first()

            results.append({
                "id": str(slot.id),
                "slot_number": slot.slot_number,
                "display_name": (
                    slot.display_name or f"Player {slot.slot_number}"
                ),
                "status": slot.status,
                "wallet_balance": str(
                    wallet.available_balance
                    if wallet else Decimal("0.00")
                ),
            })

        return Response({
            "major_account_id": str(account.id),
            "major_account_name": account.name,
            "account_status": account.status,
            "players": results,
        })


class PlayerCreditTransferView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request, major_account_id, player_slot_id):
        if not is_major_owner(request.user):
            return Response(
                {"detail": "Major account owner access is required."},
                status=403,
            )

        direction = request.data.get("direction")
        amount = parse_positive_amount(request.data.get("amount"))
        idempotency_key = validate_idempotency_key(
            request.data.get("idempotency_key")
        )

        if direction not in ("CREDIT", "DEBIT"):
            return Response(
                {"detail": "direction must be CREDIT or DEBIT."},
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

        if idempotency_key is None:
            return Response(
                {"detail": "A valid UUID idempotency_key is required."},
                status=400,
            )

        try:
            with transaction.atomic():
                account = MajorAccount.objects.select_for_update().filter(
                    id=major_account_id,
                    owner=request.user,
                ).first()

                if account is None:
                    return Response(
                        {"detail": "Major account not found."},
                        status=404,
                    )

                if account.status != MajorAccount.Status.ACTIVE:
                    return Response(
                        {"detail": "Major account is not active."},
                        status=409,
                    )

                slot = PlayerSlot.objects.select_for_update().filter(
                    id=player_slot_id,
                    major_account=account,
                ).first()

                if slot is None:
                    return Response(
                        {
                            "detail": (
                                "Player slot not found in this account."
                            )
                        },
                        status=404,
                    )

                if slot.status != PlayerSlot.Status.ACTIVE:
                    return Response(
                        {
                            "detail": (
                                "Only active player slots can be "
                                "credited or debited."
                            )
                        },
                        status=409,
                    )

                if LedgerTransaction.objects.filter(
                    idempotency_key=idempotency_key
                ).exists():
                    return Response(
                        {"detail": "This request key has already been used."},
                        status=409,
                    )

                major_wallet_id = Wallet.objects.filter(
                    major_account=account
                ).values_list("id", flat=True).first()

                player_wallet_id = Wallet.objects.filter(
                    player_slot=slot
                ).values_list("id", flat=True).first()

                if major_wallet_id is None or player_wallet_id is None:
                    return Response(
                        {"detail": "A required wallet is missing."},
                        status=409,
                    )

                locked_wallets = {
                    wallet.id: wallet
                    for wallet in Wallet.objects.select_for_update()
                    .filter(id__in=[major_wallet_id, player_wallet_id])
                    .order_by("id")
                }

                major_wallet = locked_wallets[major_wallet_id]
                player_wallet = locked_wallets[player_wallet_id]

                if direction == "CREDIT":
                    source = major_wallet
                    destination = player_wallet
                    description = f"Credit to Player {slot.slot_number}"
                    ledger_type = (
                        LedgerTransaction.TransactionType.ALLOCATION
                    )
                else:
                    source = player_wallet
                    destination = major_wallet
                    description = f"Debit from Player {slot.slot_number}"
                    ledger_type = (
                        LedgerTransaction.TransactionType.ADJUSTMENT
                    )

                if source.available_balance < amount:
                    return Response(
                        {
                            "detail": (
                                "Insufficient available virtual credits."
                            )
                        },
                        status=409,
                    )

                ledger_transaction = LedgerTransaction.objects.create(
                    idempotency_key=idempotency_key,
                    transaction_type=ledger_type,
                    description=description,
                    created_by=request.user,
                )

                source.available_balance -= amount
                destination.available_balance += amount

                source.save(
                    update_fields=["available_balance", "updated_at"]
                )
                destination.save(
                    update_fields=["available_balance", "updated_at"]
                )

                LedgerEntry.objects.create(
                    transaction=ledger_transaction,
                    wallet=source,
                    direction=LedgerEntry.Direction.DEBIT,
                    amount=amount,
                )

                LedgerEntry.objects.create(
                    transaction=ledger_transaction,
                    wallet=destination,
                    direction=LedgerEntry.Direction.CREDIT,
                    amount=amount,
                )

                return Response({
                    "detail": "Virtual credit transfer completed.",
                    "reference": str(ledger_transaction.reference),
                    "direction": direction,
                    "amount": str(amount),
                    "major_account_balance": str(
                        major_wallet.available_balance
                    ),
                    "player_balance": str(
                        player_wallet.available_balance
                    ),
                }, status=200)

        except IntegrityError:
            return Response(
                {
                    "detail": (
                        "The request could not be recorded. Check the "
                        "request key and transaction history before retrying."
                    )
                },
                status=409,
            )



class MajorAccountCreditReturnView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request, major_account_id):
        if not is_major_owner(request.user):
            return Response(
                {"detail": "Major account owner access is required."},
                status=403,
            )

        amount = parse_positive_amount(request.data.get("amount"))
        idempotency_key = validate_idempotency_key(
            request.data.get("idempotency_key")
        )
        description = request.data.get(
            "description",
            "Return credits to funding account",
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

        if idempotency_key is None:
            return Response(
                {"detail": "A valid UUID idempotency_key is required."},
                status=400,
            )

        if not isinstance(description, str) or len(description) > 255:
            return Response(
                {"detail": "description must be text of at most 255 characters."},
                status=400,
            )

        try:
            with transaction.atomic():
                account = MajorAccount.objects.select_for_update().filter(
                    id=major_account_id,
                    owner=request.user,
                ).first()

                if account is None:
                    return Response(
                        {"detail": "Major account not found."},
                        status=404,
                    )

                if account.status != MajorAccount.Status.ACTIVE:
                    return Response(
                        {"detail": "Major account is not active."},
                        status=409,
                    )

                if LedgerTransaction.objects.filter(
                    idempotency_key=idempotency_key
                ).exists():
                    return Response(
                        {"detail": "This request key has already been used."},
                        status=409,
                    )

                # Credits go back to whoever funds this account: its owner
                # account, or the reserve for accounts not yet assigned one.
                reserve_id = Wallet.objects.filter(
                    **(
                        {"owner_account": account.owner_account_id}
                        if account.owner_account_id
                        else {"platform_reserve": True}
                    )
                ).values_list("id", flat=True).first()

                major_wallet_id = Wallet.objects.filter(
                    major_account=account
                ).values_list("id", flat=True).first()

                if reserve_id is None or major_wallet_id is None:
                    return Response(
                        {"detail": "A required wallet is missing."},
                        status=409,
                    )

                if reserve_id == major_wallet_id:
                    return Response(
                        {"detail": "Invalid wallet configuration."},
                        status=409,
                    )

                # Lock both wallets in a consistent order.
                locked_wallets = {
                    wallet.id: wallet
                    for wallet in Wallet.objects.select_for_update()
                    .filter(id__in=[reserve_id, major_wallet_id])
                    .order_by("id")
                }

                reserve_wallet = locked_wallets.get(reserve_id)
                major_wallet = locked_wallets.get(major_wallet_id)

                if reserve_wallet is None or major_wallet is None:
                    return Response(
                        {"detail": "A required wallet could not be locked."},
                        status=409,
                    )

                if major_wallet.available_balance < amount:
                    return Response(
                        {
                            "detail": (
                                "Insufficient available virtual credits "
                                "in the major account."
                            )
                        },
                        status=409,
                    )

                maximum_balance = Decimal("10000000000000000")

                if reserve_wallet.available_balance + amount >= maximum_balance:
                    return Response(
                        {"detail": "Return would exceed the reserve maximum balance."},
                        status=400,
                    )

                ledger_transaction = LedgerTransaction.objects.create(
                    idempotency_key=idempotency_key,
                    transaction_type=(
                        LedgerTransaction.TransactionType.ADJUSTMENT
                    ),
                    description=(
                        description.strip()
                        or f"Return credits from {account.name} to funding account"
                    ),
                    created_by=request.user,
                )

                major_wallet.available_balance -= amount
                reserve_wallet.available_balance += amount

                major_wallet.save(
                    update_fields=["available_balance", "updated_at"]
                )
                reserve_wallet.save(
                    update_fields=["available_balance", "updated_at"]
                )

                LedgerEntry.objects.create(
                    transaction=ledger_transaction,
                    wallet=major_wallet,
                    direction=LedgerEntry.Direction.DEBIT,
                    amount=amount,
                )

                LedgerEntry.objects.create(
                    transaction=ledger_transaction,
                    wallet=reserve_wallet,
                    direction=LedgerEntry.Direction.CREDIT,
                    amount=amount,
                )

                return Response(
                    {
                        "detail": "Virtual credits returned successfully.",
                        "reference": str(ledger_transaction.reference),
                        "amount": str(amount),
                        "major_account_id": str(account.id),
                        "major_account_name": account.name,
                        "major_account_balance": str(
                            major_wallet.available_balance
                        ),
                        "reserve_balance": str(
                            reserve_wallet.available_balance
                        ),
                    },
                    status=201,
                )

        except IntegrityError:
            return Response(
                {
                    "detail": (
                        "The return could not be recorded. Check "
                        "transaction history before retrying."
                    )
                },
                status=409,
            )


class PlatformCreditIssuanceView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request):
        if not is_platform_admin(request.user):
            return Response(
                {"detail": "Platform administrator access is required."},
                status=403,
            )

        amount = parse_positive_amount(request.data.get("amount"))
        idempotency_key = validate_idempotency_key(
            request.data.get("idempotency_key")
        )
        description = request.data.get(
            "description",
            "Platform virtual-credit issuance",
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

        if idempotency_key is None:
            return Response(
                {"detail": "A valid UUID idempotency_key is required."},
                status=400,
            )

        if not isinstance(description, str) or len(description) > 255:
            return Response(
                {
                    "detail": (
                        "description must be text of at most 255 characters."
                    )
                },
                status=400,
            )

        try:
            with transaction.atomic():
                if LedgerTransaction.objects.filter(
                    idempotency_key=idempotency_key
                ).exists():
                    return Response(
                        {
                            "detail": (
                                "This request key has already been used."
                            )
                        },
                        status=409,
                    )

                reserve_wallet = Wallet.objects.select_for_update().filter(
                    platform_reserve=True
                ).first()

                if reserve_wallet is None:
                    return Response(
                        {
                            "detail": (
                                "Platform reserve wallet is missing. "
                                "Create it before issuing credits."
                            )
                        },
                        status=409,
                    )

                new_balance = reserve_wallet.available_balance + amount

                if new_balance >= Decimal("10000000000000000"):
                    return Response(
                        {
                            "detail": (
                                "Issuance would exceed the reserve "
                                "wallet's maximum balance."
                            )
                        },
                        status=400,
                    )

                ledger_transaction = LedgerTransaction.objects.create(
                    idempotency_key=idempotency_key,
                    transaction_type=(
                        LedgerTransaction.TransactionType.ISSUANCE
                    ),
                    description=description.strip()
                    or "Platform virtual-credit issuance",
                    created_by=request.user,
                )

                reserve_wallet.available_balance = new_balance
                reserve_wallet.save(
                    update_fields=["available_balance", "updated_at"]
                )

                # Issuance is a minting event, not a wallet-to-wallet transfer.
                LedgerEntry.objects.create(
                    transaction=ledger_transaction,
                    wallet=reserve_wallet,
                    direction=LedgerEntry.Direction.CREDIT,
                    amount=amount,
                )

                return Response({
                    "detail": "Virtual credits issued successfully.",
                    "reference": str(ledger_transaction.reference),
                    "transaction_type": (
                        ledger_transaction.transaction_type
                    ),
                    "amount": str(amount),
                    "reserve_balance": str(
                        reserve_wallet.available_balance
                    ),
                }, status=201)

        except IntegrityError:
            return Response(
                {
                    "detail": (
                        "The issuance could not be recorded. The request "
                        "key may already have been used; check transaction "
                        "history before retrying."
                    )
                },
                status=409,
            )


def parse_uuid(raw):
    try:
        return UUID(str(raw))
    except (ValueError, TypeError, AttributeError):
        return None


def wallet_id(**owner):
    return Wallet.objects.filter(**owner).values_list("id", flat=True).first()


def run_transfer(request, *, default_description, transaction_type, resolve):
    """
    Validate amount/key/description, then move credits. `resolve()` returns
    (source_wallet_id, destination_wallet_id) and may raise TransferError.
    """
    amount = parse_positive_amount(request.data.get("amount"))
    key = validate_idempotency_key(request.data.get("idempotency_key"))
    description = request.data.get("description", "")

    if amount is None:
        return Response(
            {"detail": "amount must be positive, with at most 2 decimal places."},
            status=400,
        )
    if key is None:
        return Response(
            {"detail": "A valid UUID idempotency_key is required."}, status=400
        )
    if not isinstance(description, str) or len(description) > 255:
        return Response(
            {"detail": "description must be text of at most 255 characters."},
            status=400,
        )

    try:
        with transaction.atomic():
            source_id, destination_id = resolve()
            record, source, destination = transfer_credits(
                source_id=source_id,
                destination_id=destination_id,
                amount=amount,
                idempotency_key=key,
                transaction_type=transaction_type,
                description=description.strip() or default_description,
                user=request.user,
            )
    except TransferError as exc:
        return Response({"detail": exc.detail}, status=exc.status)

    return Response({
        "detail": "Virtual credits transferred successfully.",
        "reference": str(record.reference),
        "transaction_type": record.transaction_type,
        "amount": str(amount),
        "source_balance": str(source.available_balance),
        "destination_balance": str(destination.available_balance),
    }, status=201)


class PlatformCreditAllocationView(APIView):
    """Platform reserve -> owner account."""

    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request):
        if not is_platform_admin(request.user):
            return Response(
                {"detail": "Platform administrator access is required."},
                status=403,
            )
        owner_id = parse_uuid(request.data.get("owner_account_id"))
        if owner_id is None:
            return Response(
                {"detail": "A valid owner_account_id UUID is required."},
                status=400,
            )

        def resolve():
            account = OwnerAccount.objects.select_for_update().filter(
                id=owner_id
            ).first()
            if account is None:
                raise TransferError("Owner account not found.", 404)
            if account.status != OwnerAccount.Status.ACTIVE:
                raise TransferError("Owner account is not active.")
            return (
                wallet_id(platform_reserve=True),
                wallet_id(owner_account=account),
            )

        return run_transfer(
            request,
            default_description="Platform funding to owner account",
            transaction_type=LedgerTransaction.TransactionType.ALLOCATION,
            resolve=resolve,
        )


def owned_active_major(owner_account, raw_id):
    account_id = parse_uuid(raw_id)
    if account_id is None:
        raise TransferError("A valid major account UUID is required.", 400)
    account = MajorAccount.objects.select_for_update().filter(
        id=account_id, owner_account=owner_account
    ).first()
    if account is None:
        raise TransferError("Major account not found.", 404)
    if account.status != MajorAccount.Status.ACTIVE:
        raise TransferError("Major account is not active.")
    return account


class OwnerFundMajorAccountView(APIView):
    """Owner account -> one of its major accounts."""

    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request):
        owner_account = active_owner_account(request.user)
        if owner_account is None:
            return Response(
                {"detail": "Active owner account access is required."},
                status=403,
            )

        def resolve():
            account = owned_active_major(
                owner_account, request.data.get("major_account_id")
            )
            return (
                wallet_id(owner_account=owner_account),
                wallet_id(major_account=account),
            )

        return run_transfer(
            request,
            default_description="Owner funding to major account",
            transaction_type=LedgerTransaction.TransactionType.ALLOCATION,
            resolve=resolve,
        )


class OwnerInterMajorTransferView(APIView):
    """Between two major accounts under the same owner account."""

    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request):
        owner_account = active_owner_account(request.user)
        if owner_account is None:
            return Response(
                {"detail": "Active owner account access is required."},
                status=403,
            )

        def resolve():
            source = owned_active_major(
                owner_account, request.data.get("source_account_id")
            )
            destination = owned_active_major(
                owner_account, request.data.get("destination_account_id")
            )
            return (
                wallet_id(major_account=source),
                wallet_id(major_account=destination),
            )

        return run_transfer(
            request,
            default_description="Inter-account transfer",
            transaction_type=LedgerTransaction.TransactionType.TRANSFER,
            resolve=resolve,
        )


def wallet_label(wallet):
    if wallet.platform_reserve:
        return "Platform reserve"
    if wallet.owner_account_id:
        return wallet.owner_account.name
    if wallet.major_account_id:
        return wallet.major_account.name
    slot = wallet.player_slot
    return f"{slot.major_account.name} - Player {slot.slot_number}"


class OwnerTransactionHistoryView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        owner_account = active_owner_account(request.user)
        if owner_account is None:
            return Response(
                {"detail": "Active owner account access is required."},
                status=403,
            )

        # Only the owner's own wallet and its major wallets: not player play.
        mine = LedgerEntry.objects.filter(
            Q(wallet__owner_account=owner_account)
            | Q(wallet__major_account__owner_account=owner_account)
        ).select_related("wallet__owner_account", "wallet__major_account")

        items = (
            LedgerTransaction.objects.filter(entries__in=mine)
            .distinct()
            .select_related("created_by")
            .prefetch_related(
                Prefetch("entries", queryset=mine, to_attr="visible")
            )
            .order_by("-created_at")[:50]
        )

        return Response({"transactions": [
            {
                "id": str(item.id),
                "reference": str(item.reference),
                "transaction_type": item.transaction_type,
                "description": item.description,
                "created_by": item.created_by.username,
                "created_at": item.created_at.isoformat(),
                "entries": [
                    {
                        "wallet_id": str(e.wallet_id),
                        "wallet_name": wallet_label(e.wallet),
                        "direction": e.direction,
                        "amount": str(e.amount),
                    }
                    for e in item.visible
                ],
            }
            for item in items
        ]})


class PlatformReserveView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        if not is_platform_admin(request.user):
            return Response(
                {"detail": "Platform administrator access is required."},
                status=403,
            )

        reserve = Wallet.objects.filter(platform_reserve=True).first()

        if reserve is None:
            return Response(
                {"detail": "Platform reserve wallet is missing."},
                status=409,
            )

        return Response({
            "available_balance": str(reserve.available_balance),
            "reserved_balance": str(reserve.reserved_balance),
        })


class PlatformTransactionHistoryView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        if not is_platform_admin(request.user):
            return Response(
                {"detail": "Platform administrator access is required."},
                status=403,
            )

        try:
            limit = int(request.query_params.get("limit", "50"))
        except (TypeError, ValueError):
            return Response(
                {"detail": "limit must be a whole number."},
                status=400,
            )

        if limit < 1 or limit > 100:
            return Response(
                {"detail": "limit must be between 1 and 100."},
                status=400,
            )

        transactions = (
            LedgerTransaction.objects
            .select_related("created_by")
            .prefetch_related("entries__wallet")
            .order_by("-created_at")[:limit]
        )

        results = []

        for item in transactions:
            entries = []

            for entry in item.entries.all():
                wallet = entry.wallet

                wallet_name = wallet_label(wallet)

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

class MajorAccountTransactionHistoryView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request, major_account_id):
        if not is_major_owner(request.user):
            return Response(
                {"detail": "Major account owner access is required."},
                status=403,
            )

        account = MajorAccount.objects.filter(
            id=major_account_id,
            owner=request.user,
        ).first()

        if account is None:
            return Response(
                {"detail": "Major account not found."},
                status=404,
            )

        try:
            limit = int(request.query_params.get("limit", "50"))
        except (TypeError, ValueError):
            return Response(
                {"detail": "limit must be a whole number."},
                status=400,
            )

        if limit < 1 or limit > 100:
            return Response(
                {"detail": "limit must be between 1 and 100."},
                status=400,
            )

        account_entries = (
            LedgerEntry.objects
            .filter(
                Q(wallet__major_account=account)
                | Q(wallet__player_slot__major_account=account)
            )
            .select_related(
                "wallet__major_account",
                "wallet__player_slot",
            )
        )

        transactions = (
            LedgerTransaction.objects
            .filter(entries__in=account_entries)
            .distinct()
            .select_related("created_by")
            .prefetch_related(
                Prefetch(
                    "entries",
                    queryset=account_entries,
                    to_attr="account_entries",
                )
            )
            .order_by("-created_at")[:limit]
        )

        results = []

        for item in transactions:
            entries = []

            for entry in item.account_entries:
                wallet = entry.wallet

                if wallet.major_account_id:
                    wallet_name = wallet.major_account.name
                elif wallet.player_slot_id:
                    player = wallet.player_slot
                    wallet_name = (
                        f"{account.name} - Player {player.slot_number}"
                    )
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