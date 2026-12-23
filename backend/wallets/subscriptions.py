"""Owner subscription: pay 15% by M-PESA, receive the full amount in credits."""

import json
import os
import uuid
from datetime import timedelta
from decimal import ROUND_CEILING, Decimal

from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import PasswordChangeComplete
from tenants.models import OwnerAccount
from tenants.views import active_owner_account, bad_request, forbidden
from wallets import mpesa, mullahc
from wallets.models import LedgerTransaction, SubscriptionPayment, Wallet
from wallets.services import TransferError, transfer_credits
from wallets.views import (
    parse_positive_amount,
    validate_idempotency_key,
    wallet_id,
)

FEE_RATE = Decimal("0.15")
Status = SubscriptionPayment.Status


def fee_for(amount):
    """15% of the amount, rounded up to whole shillings (M-PESA has no cents)."""
    return int((amount * FEE_RATE).to_integral_value(rounding=ROUND_CEILING))


def normalize_phone(raw):
    digits = str(raw or "").replace(" ", "").removeprefix("+")
    if digits.startswith("254"):
        digits = digits[3:]
    elif digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 9 and digits[0] in "17" and digits.isascii() and digits.isdigit():
        return "254" + digits
    return None


def callback_token(payment_id):
    return salted_hmac("mpesa-callback", str(payment_id)).hexdigest()


def active_provider():
    name = os.getenv("PAYMENT_PROVIDER", "daraja").strip().lower()
    return name if name in ("daraja", "mullahc") else None


def start_prompt(payment, owner):
    """Return (merchant_request_id, provider reference)."""
    if payment.provider == "mullahc":
        base = os.getenv("MULLAHC_CALLBACK_BASE_URL", "").rstrip("/")
        return "", mullahc.direct_charge(
            phone=payment.phone,
            amount=payment.fee_amount,
            transaction_id=str(payment.id),
            ipn_url=base + reverse("mullahc-webhook") if base else "",
        )
    return mpesa.stk_push(
        phone=payment.phone,
        amount=payment.fee_amount,
        reference=owner.name,
        callback_path=reverse(
            "mpesa-callback", args=[payment.id, callback_token(payment.id)]
        ),
    )


def check_status(payment):
    """Return ("PAID" | "FAILED" | "PENDING", description) from the provider."""
    if payment.provider != "mullahc":
        return mpesa.stk_query(payment.checkout_request_id)

    data = mullahc.payment(payment.checkout_request_id)
    state = data.get("status")
    if state == "failed":
        return "FAILED", str(data.get("failure_reason") or "Payment failed.")[:255]
    if state != "success":
        return "PENDING", ""
    try:
        amount = Decimal(str(data.get("amount")))
    except ArithmeticError:
        amount = None
    if (
        amount != payment.fee_amount
        or data.get("currency") != "KES"
        or data.get("transaction_id") != str(payment.id)
    ):
        SubscriptionPayment.objects.filter(pk=payment.pk).update(
            result_desc="Payment details do not match. Contact the administrator."
        )
        return "PENDING", ""
    return "PAID", "Payment confirmed."


def serialize(payment):
    return {
        "id": str(payment.id),
        "fund_amount": str(payment.fund_amount),
        "fee_amount": payment.fee_amount,
        "phone": payment.phone,
        "status": payment.status,
        "detail": payment.result_desc,
        "mpesa_receipt": payment.mpesa_receipt,
        "created_at": payment.created_at.isoformat(),
    }


def credit_if_paid(payment_id):
    """Move the credits for a confirmed payment, exactly once."""
    with transaction.atomic():
        payment = SubscriptionPayment.objects.select_for_update().get(pk=payment_id)
        if payment.status != Status.PAID:
            return payment
        try:
            transfer_credits(
                source_id=wallet_id(platform_reserve=True),
                destination_id=wallet_id(owner_account=payment.owner_account_id),
                amount=payment.fund_amount,
                idempotency_key=payment.id,
                transaction_type=LedgerTransaction.TransactionType.ALLOCATION,
                description=f"Subscription funding {payment.mpesa_receipt}".strip(),
                user=payment.created_by,
            )
        except TransferError as exc:
            # The money has been received, so keep it PAID and retry later.
            payment.result_desc = f"Payment received; credits waiting: {exc.detail}"[:255]
        else:
            payment.status = Status.COMPLETED
            payment.result_desc = "Payment confirmed and account funded."
        payment.save()
        return payment


def reconcile(payment):
    """Ask the provider for the truth. A callback body is never trusted alone."""
    if payment.status in (Status.PENDING, Status.FAILED) and payment.checkout_request_id:
        try:
            outcome, description = check_status(payment)
        except mpesa.MpesaError:
            return payment
        if outcome != "PENDING":
            SubscriptionPayment.objects.filter(
                pk=payment.pk, status__in=[Status.PENDING, Status.FAILED]
            ).update(status=outcome, result_desc=description)
            if outcome == "PAID" and payment.provider == "mullahc":
                SubscriptionPayment.objects.filter(
                    pk=payment.pk, mpesa_receipt=""
                ).update(mpesa_receipt=payment.checkout_request_id[:30])
            payment.refresh_from_db()
    if payment.status == Status.PAID:
        payment = credit_if_paid(payment.pk)
    return payment


class OwnerSubscriptionListCreateView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        owner = active_owner_account(request.user)
        if owner is None:
            return forbidden("Active owner account")
        recent = list(owner.subscription_payments.order_by("-created_at")[:10])
        since = timezone.now() - timedelta(days=1)
        return Response({"payments": [
            serialize(
                reconcile(p)
                if p.status == Status.PAID
                or (p.status == Status.PENDING and p.created_at > since)
                else p
            )
            for p in recent
        ]})

    def post(self, request):
        owner = active_owner_account(request.user)
        if owner is None:
            return forbidden("Active owner account")

        amount = parse_positive_amount(request.data.get("amount"))
        key = validate_idempotency_key(request.data.get("idempotency_key"))
        phone = normalize_phone(request.data.get("phone"))
        if amount is None:
            return bad_request("Enter a positive amount with at most 2 decimals.")
        if key is None:
            return bad_request("A valid UUID idempotency_key is required.")
        if phone is None:
            return bad_request("Enter a Safaricom number such as 0712345678.")
        fee = fee_for(amount)
        provider = active_provider()
        if provider is None:
            return bad_request("The payment provider setting is invalid.", 503)
        if fee > mpesa.MAX_STK_AMOUNT:
            return bad_request("The 15% fee is above the M-PESA limit of 250,000.")

        with transaction.atomic():
            OwnerAccount.objects.select_for_update().get(pk=owner.pk)
            if SubscriptionPayment.objects.filter(id=key).exists():
                return bad_request("This request has already been sent.", 409)
            if owner.subscription_payments.filter(
                status=Status.PENDING,
                created_at__gt=timezone.now() - timedelta(minutes=2),
            ).exists():
                return bad_request(
                    "A payment prompt is already waiting. Complete it or wait "
                    "two minutes.", 409,
                )
            # Do not take money the platform cannot currently honour.
            reserve = Wallet.objects.filter(platform_reserve=True).first()
            if reserve is None or reserve.available_balance < amount:
                return bad_request(
                    "The platform cannot fund that amount right now. Contact "
                    "the platform administrator.", 409,
                )
            payment = SubscriptionPayment.objects.create(
                id=key, owner_account=owner, created_by=request.user,
                fund_amount=amount, fee_amount=fee, phone=phone,
                provider=provider,
            )

        try:
            merchant_id, checkout_id = start_prompt(payment, owner)
        except mpesa.MpesaRejected as exc:
            payment.status = Status.FAILED
            payment.result_desc = str(exc)[:255]
            payment.save()
            return bad_request(payment.result_desc, 502)
        except mpesa.MpesaError:
            # The prompt may have gone out; the callback can still settle it.
            payment.result_desc = "Waiting for M-PESA. Check your phone."
            payment.save()
            return Response(serialize(payment), status=202)

        SubscriptionPayment.objects.filter(pk=payment.pk).update(
            merchant_request_id=merchant_id, checkout_request_id=checkout_id
        )
        payment.refresh_from_db()
        return Response(serialize(payment), status=201)


class OwnerSubscriptionDetailView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request, payment_id):
        owner = active_owner_account(request.user)
        if owner is None:
            return forbidden("Active owner account")
        payment = owner.subscription_payments.filter(pk=payment_id).first()
        if payment is None:
            return bad_request("Payment not found.", 404)
        # Give the customer a few seconds before querying Safaricom.
        if timezone.now() - payment.created_at > timedelta(seconds=8):
            payment = reconcile(payment)
        return Response(serialize(payment))


class MpesaCallbackView(APIView):
    """Called by Safaricom. The URL carries a per-payment signature."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []

    def post(self, request, payment_id, token):
        if not constant_time_compare(token, callback_token(payment_id)):
            return Response(status=404)
        payment = SubscriptionPayment.objects.filter(pk=payment_id).first()
        try:
            body = request.data["Body"]["stkCallback"]
            checkout_id = str(body["CheckoutRequestID"])[:100]
            items = body.get("CallbackMetadata", {}).get("Item", [])
            receipt = next(
                (str(i.get("Value", "")) for i in items
                 if i.get("Name") == "MpesaReceiptNumber"), "",
            )[:30]
        except (KeyError, TypeError, AttributeError):
            return Response(status=400)

        if payment and payment.checkout_request_id in (None, checkout_id):
            payment.checkout_request_id = checkout_id
            payment.mpesa_receipt = receipt or payment.mpesa_receipt
            try:
                with transaction.atomic():
                    payment.save(update_fields=[
                        "checkout_request_id", "mpesa_receipt", "updated_at"
                    ])
            except IntegrityError:
                return Response(status=400)
            reconcile(payment)
        return Response({"ResultCode": 0, "ResultDesc": "Accepted"})


class MullahcWebhookView(APIView):
    """Signed notification from Mullahc. It only triggers a status check."""

    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = []

    def post(self, request):
        raw = request.body
        if not mullahc.valid_signature(
            raw,
            request.headers.get("X-Mullahc-Timestamp", ""),
            request.headers.get("X-Mullahc-Signature", ""),
        ):
            return Response(status=401)
        try:
            data = json.loads(raw)["data"]
            payment_id = uuid.UUID(data["transaction_id"])
            reference = str(data["reference"])[:100]
        except (ValueError, KeyError, TypeError, AttributeError):
            return Response({"ok": True, "ignored": True})

        payment = SubscriptionPayment.objects.filter(
            pk=payment_id, provider="mullahc"
        ).first()
        if payment and payment.checkout_request_id in (None, reference):
            # The reference is missing if the original request timed out.
            SubscriptionPayment.objects.filter(pk=payment.pk).update(
                checkout_request_id=reference
            )
            payment.refresh_from_db()
            reconcile(payment)
        return Response({"ok": True})
