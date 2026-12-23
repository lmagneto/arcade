import secrets
import string

from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import IntegrityError, transaction
from accounts.permissions import PasswordChangeComplete

from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from game.models import GameRound, PlayerBet
from tenants.models import MajorAccount, OwnerAccount
from wallets.models import Wallet


def is_platform_admin(user):
    return (
        user.is_authenticated
        and user.is_staff
        and getattr(user, "role", None) == User.Role.PLATFORM_ADMIN
    )


def generate_temporary_password(length=20):
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*()-_=+"
    while True:
        password = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(c.islower() for c in password)
            and any(c.isupper() for c in password)
            and any(c.isdigit() for c in password)
            and any(c in "!@#$%^&*()-_=+" for c in password)
        ):
            return password


def active_owner_account(user):
    """The caller's owner account, or None if they may not act as one."""
    if getattr(user, "role", None) != User.Role.OWNER:
        return None
    return OwnerAccount.objects.filter(
        user=user, status=OwnerAccount.Status.ACTIVE
    ).first()


def forbidden(who):
    return Response(
        {"detail": f"{who} access is required."},
        status=status.HTTP_403_FORBIDDEN,
    )


def bad_request(detail, code=status.HTTP_400_BAD_REQUEST):
    return Response({"detail": detail}, status=code)


def validate_new_login(data):
    """Return (name, username, email, error_response)."""
    name = data.get("name")
    username = data.get("username")
    email = data.get("email", "")

    if not isinstance(name, str) or not name.strip():
        return None, None, None, bad_request("An account name is required.")
    if len(name.strip()) > 150:
        return None, None, None, bad_request(
            "Account name must be at most 150 characters."
        )
    if not isinstance(username, str) or not username.strip():
        return None, None, None, bad_request("A username is required.")
    username = username.strip()
    if len(username) > 150:
        return None, None, None, bad_request(
            "Username must be at most 150 characters."
        )
    if User.objects.filter(username__iexact=username).exists():
        return None, None, None, bad_request(
            "That username is already in use.", status.HTTP_409_CONFLICT
        )
    if not isinstance(email, str) or len(email) > 254:
        return None, None, None, bad_request(
            "Email must be text of at most 254 characters."
        )
    return name.strip(), username, email.strip(), None


def create_login(*, username, email, role):
    """Create a user with a one-time password. Call inside a transaction."""
    temporary_password = generate_temporary_password()
    user = User(
        username=username,
        email=email,
        role=role,
        is_active=True,
        must_change_password=True,
    )
    user.set_password(temporary_password)
    password_validation.validate_password(temporary_password, user=user)
    user.save()
    return user, temporary_password


def set_chosen_password(user, new_password):
    """A password picked by the manager. The user must still replace it."""
    if not isinstance(new_password, str):
        return bad_request("new_password must be text.")
    try:
        password_validation.validate_password(new_password, user=user)
    except DjangoValidationError as exc:
        return bad_request(list(exc.messages))

    user.set_password(new_password)
    user.must_change_password = True
    user.save(update_fields=["password", "must_change_password"])

    return Response({
        "detail": "Password changed. It must be replaced at next login.",
        "owner_username": user.username,
        "must_change_password": True,
    })


def reset_login_password(user):
    for _ in range(6):
        temporary_password = generate_temporary_password()
        try:
            password_validation.validate_password(temporary_password, user=user)
            break
        except DjangoValidationError:
            continue
    else:
        return bad_request(
            "Could not generate a valid temporary password. Please retry.",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    user.set_password(temporary_password)
    user.must_change_password = True
    user.save(update_fields=["password", "must_change_password"])

    return Response({
        "detail": "Temporary password generated. It must be changed at next login.",
        "owner_username": user.username,
        "must_change_password": True,
        "temporary_password": temporary_password,
    })


def serialize_account(account, user):
    wallet = getattr(account, "wallet", None)
    return {
        "id": str(account.id),
        "name": account.name,
        "status": account.status,
        "owner_id": user.id,
        "owner_username": user.username,
        "owner_email": user.email,
        "wallet_balance": str(wallet.available_balance if wallet else "0.00"),
        "created_at": account.created_at.isoformat(),
    }


def serialize_major(account):
    return {
        **serialize_account(account, account.owner),
        "account_code": str(account.account_code),
        "owner_account_name": (
            account.owner_account.name if account.owner_account_id else None
        ),
    }


def create_account_response(data, *, role, build, serialize):
    name, username, email, error = validate_new_login(data)
    if error:
        return error

    try:
        with transaction.atomic():
            user, temporary_password = create_login(
                username=username, email=email, role=role
            )
            account = build(name, user)
    except DjangoValidationError as exc:
        return bad_request(list(exc.messages))
    except IntegrityError:
        return bad_request(
            "The account could not be created because of a conflicting record.",
            status.HTTP_409_CONFLICT,
        )

    return Response(
        {
            "detail": "Account created. Provide the temporary password securely.",
            "account": {**serialize(account), "must_change_password": True},
            "temporary_password": temporary_password,
        },
        status=status.HTTP_201_CREATED,
    )


class PlatformOwnerAccountListCreateView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        if not is_platform_admin(request.user):
            return forbidden("Platform administrator")
        accounts = OwnerAccount.objects.select_related("user", "wallet").order_by("name")
        return Response({
            "accounts": [serialize_account(a, a.user) for a in accounts]
        })

    def post(self, request):
        if not is_platform_admin(request.user):
            return forbidden("Platform administrator")

        def build(name, user):
            account = OwnerAccount.objects.create(name=name, user=user)
            Wallet.objects.create(owner_account=account)
            return account

        return create_account_response(
            request.data,
            role=User.Role.OWNER,
            build=build,
            serialize=lambda a: serialize_account(a, a.user),
        )


class ResetOwnerAccountPasswordView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request, owner_account_id):
        if not is_platform_admin(request.user):
            return forbidden("Platform administrator")
        account = OwnerAccount.objects.select_related("user").filter(
            pk=owner_account_id
        ).first()
        if account is None:
            return bad_request("Owner account not found.", status.HTTP_404_NOT_FOUND)
        return reset_login_password(account.user)


class PlatformMajorAccountListView(APIView):
    """Read-only oversight. Owner accounts create and manage major accounts."""

    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        if not is_platform_admin(request.user):
            return forbidden("Platform administrator")
        accounts = MajorAccount.objects.select_related(
            "owner", "owner_account", "wallet"
        ).order_by("name")
        return Response({"accounts": [serialize_major(a) for a in accounts]})


class OwnerMajorAccountListCreateView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        owner_account = active_owner_account(request.user)
        if owner_account is None:
            return forbidden("Active owner account")
        accounts = owner_account.major_accounts.select_related(
            "owner", "owner_account", "wallet"
        ).order_by("name")
        wallet = Wallet.objects.filter(owner_account=owner_account).first()
        return Response({
            "owner_account": {
                "id": str(owner_account.id),
                "name": owner_account.name,
                "wallet_balance": str(wallet.available_balance if wallet else "0.00"),
            },
            "accounts": [serialize_major(a) for a in accounts],
        })

    def post(self, request):
        owner_account = active_owner_account(request.user)
        if owner_account is None:
            return forbidden("Active owner account")

        def build(name, user):
            account = MajorAccount.objects.create(
                name=name, owner=user, owner_account=owner_account
            )
            Wallet.objects.create(major_account=account)
            return account

        return create_account_response(
            request.data,
            role=User.Role.MAJOR_OWNER,
            build=build,
            serialize=serialize_major,
        )


class ResetMajorOwnerPasswordView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request, major_account_id):
        owner_account = active_owner_account(request.user)
        if owner_account is None:
            return forbidden("Active owner account")
        account = owner_account.major_accounts.select_related("owner").filter(
            pk=major_account_id
        ).first()
        if account is None:
            return bad_request("Major account not found.", status.HTTP_404_NOT_FOUND)
        new_password = request.data.get("new_password")
        if new_password not in (None, ""):
            return set_chosen_password(account.owner, new_password)
        return reset_login_password(account.owner)


class OwnerMajorAccountStatusView(APIView):
    """Activate or deactivate one of the caller's major accounts."""

    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request, major_account_id):
        owner_account = active_owner_account(request.user)
        if owner_account is None:
            return forbidden("Active owner account")

        new_status = request.data.get("status")
        if new_status not in MajorAccount.Status.values:
            return bad_request("status must be ACTIVE or SUSPENDED.")

        with transaction.atomic():
            # Same lock order as place_bet, so no bet can slip in meanwhile.
            GameRound.objects.select_for_update().order_by("-round_number").first()
            account = (
                MajorAccount.objects.select_for_update()
                .filter(pk=major_account_id, owner_account=owner_account)
                .first()
            )
            if account is None:
                return bad_request(
                    "Major account not found.", status.HTTP_404_NOT_FOUND
                )
            # A suspended account's devices are rejected, so players could
            # not cash out a bet that is still in play.
            if new_status == MajorAccount.Status.SUSPENDED and (
                PlayerBet.objects.filter(
                    major_account=account, status=PlayerBet.Status.PLACED
                ).exists()
            ):
                return bad_request(
                    "This account has bets in play. Try again after the round.",
                    status.HTTP_409_CONFLICT,
                )
            account.status = new_status
            account.save(update_fields=["status", "updated_at"])

        return Response({"id": str(account.id), "status": account.status})
