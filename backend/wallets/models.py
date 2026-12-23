
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q


class Wallet(models.Model):
    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    owner_account = models.OneToOneField(
        "tenants.OwnerAccount",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="wallet",
    )
    major_account = models.OneToOneField(
        "tenants.MajorAccount",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="wallet",
    )
    player_slot = models.OneToOneField(
        "tenants.PlayerSlot",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="wallet",
    )
    platform_reserve = models.BooleanField(default=False)
    available_balance = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
    )
    reserved_balance = models.DecimalField(
        max_digits=18,
        decimal_places=2,
        default=0,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(
                        owner_account__isnull=True,
                        major_account__isnull=False,
                        player_slot__isnull=True,
                        platform_reserve=False,
                    )
                    | Q(
                        owner_account__isnull=True,
                        major_account__isnull=True,
                        player_slot__isnull=False,
                        platform_reserve=False,
                    )
                    | Q(
                        owner_account__isnull=True,
                        major_account__isnull=True,
                        player_slot__isnull=True,
                        platform_reserve=True,
                    )
                    | Q(
                        owner_account__isnull=False,
                        major_account__isnull=True,
                        player_slot__isnull=True,
                        platform_reserve=False,
                    )
                ),
                name="wallet_exactly_one_owner",
            ),
            models.UniqueConstraint(
                fields=["platform_reserve"],
                condition=Q(platform_reserve=True),
                name="single_platform_reserve_wallet",
            ),
            models.CheckConstraint(
                condition=Q(available_balance__gte=0),
                name="wallet_available_nonnegative",
            ),
            models.CheckConstraint(
                condition=Q(reserved_balance__gte=0),
                name="wallet_reserved_nonnegative",
            ),
        ]

    def __str__(self):
        if self.platform_reserve:
            return "Platform virtual-credit reserve"

        owner = self.owner_account or self.major_account or self.player_slot
        return f"Wallet for {owner}"


class LedgerTransaction(models.Model):
    class TransactionType(models.TextChoices):
        ISSUANCE = "ISSUANCE", "Virtual credit issuance"
        ALLOCATION = "ALLOCATION", "Credit allocation"
        RESERVATION = "RESERVATION", "Reservation"
        RELEASE = "RELEASE", "Reservation release"
        SETTLEMENT = "SETTLEMENT", "Game settlement"
        ADJUSTMENT = "ADJUSTMENT", "Administrative adjustment"
        TRANSFER = "TRANSFER", "Inter-account transfer"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    reference = models.UUIDField(
        default=uuid.uuid4,
        unique=True,
        editable=False,
    )
    idempotency_key = models.CharField(
        max_length=100,
        unique=True,
    )
    transaction_type = models.CharField(
        max_length=20,
        choices=TransactionType.choices,
    )
    description = models.CharField(
        max_length=255,
        blank=True,
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="wallet_transactions",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.transaction_type} - {self.reference}"


class LedgerEntry(models.Model):
    class Direction(models.TextChoices):
        DEBIT = "DEBIT", "Debit"
        CREDIT = "CREDIT", "Credit"

    id = models.UUIDField(
        primary_key=True,
        default=uuid.uuid4,
        editable=False,
    )
    transaction = models.ForeignKey(
        LedgerTransaction,
        on_delete=models.PROTECT,
        related_name="entries",
    )
    wallet = models.ForeignKey(
        Wallet,
        on_delete=models.PROTECT,
        related_name="entries",
    )
    direction = models.CharField(
        max_length=6,
        choices=Direction.choices,
    )
    amount = models.DecimalField(
        max_digits=18,
        decimal_places=2,
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=Q(amount__gt=0),
                name="ledger_entry_amount_positive",
            ),
        ]

    def __str__(self):
        return f"{self.direction} {self.amount}"


class SubscriptionPayment(models.Model):
    """An owner's M-PESA payment for a block of credits."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Waiting for payment"
        PAID = "PAID", "Paid, credits not yet moved"
        COMPLETED = "COMPLETED", "Completed"
        FAILED = "FAILED", "Failed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner_account = models.ForeignKey(
        "tenants.OwnerAccount",
        on_delete=models.PROTECT,
        related_name="subscription_payments",
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    fund_amount = models.DecimalField(max_digits=18, decimal_places=2)
    fee_amount = models.PositiveIntegerField()
    phone = models.CharField(max_length=12)
    provider = models.CharField(max_length=10, default="daraja")
    status = models.CharField(
        max_length=10, choices=Status.choices, default=Status.PENDING
    )
    merchant_request_id = models.CharField(max_length=100, blank=True)
    checkout_request_id = models.CharField(
        max_length=100, null=True, blank=True, unique=True
    )
    mpesa_receipt = models.CharField(max_length=30, blank=True)
    result_desc = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
