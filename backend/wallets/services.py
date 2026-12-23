from decimal import Decimal

from django.db import IntegrityError, transaction

from wallets.models import LedgerEntry, LedgerTransaction, Wallet

MAX_BALANCE = Decimal("10000000000000000")


class TransferError(Exception):
    def __init__(self, detail, status=409):
        super().__init__(detail)
        self.detail = detail
        self.status = status


def transfer_credits(
    *, source_id, destination_id, amount, idempotency_key,
    transaction_type, description, user,
):
    """
    Move credits between two wallets as one balanced ledger transaction.
    Returns (ledger_transaction, source_wallet, destination_wallet).
    """
    if source_id is None or destination_id is None:
        raise TransferError("A required wallet is missing.")
    if source_id == destination_id:
        raise TransferError("Source and destination must be different.", 400)

    try:
        with transaction.atomic():
            # Lock in id order so opposite transfers cannot deadlock.
            wallets = {
                w.id: w
                for w in Wallet.objects.select_for_update()
                .filter(id__in=[source_id, destination_id])
                .order_by("id")
            }
            source = wallets[source_id]
            destination = wallets[destination_id]

            if LedgerTransaction.objects.filter(
                idempotency_key=idempotency_key
            ).exists():
                raise TransferError("This request key has already been used.")
            if source.available_balance < amount:
                raise TransferError("Insufficient available virtual credits.")
            if destination.available_balance + amount >= MAX_BALANCE:
                raise TransferError("Destination balance limit exceeded.", 400)

            record = LedgerTransaction.objects.create(
                idempotency_key=idempotency_key,
                transaction_type=transaction_type,
                description=description[:255],
                created_by=user,
            )
            source.available_balance -= amount
            destination.available_balance += amount
            for wallet, direction in (
                (source, LedgerEntry.Direction.DEBIT),
                (destination, LedgerEntry.Direction.CREDIT),
            ):
                wallet.save(update_fields=["available_balance", "updated_at"])
                LedgerEntry.objects.create(
                    transaction=record,
                    wallet=wallet,
                    direction=direction,
                    amount=amount,
                )
            return record, source, destination
    except IntegrityError:
        raise TransferError(
            "The transfer could not be recorded. Check transaction history "
            "before retrying."
        )
