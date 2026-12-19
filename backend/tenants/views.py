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
from tenants.models import MajorAccount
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




class PlatformOwnerListCreateView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        if not is_platform_admin(request.user):
            return Response({"detail": "Platform administrator access is required."}, status=403)
        owners = User.objects.filter(role=User.Role.MAJOR_OWNER, is_active=True).order_by("username")
        results = []
        for owner in owners:
            wallet = Wallet.objects.filter(owner=owner).first()
            results.append({
                "id": owner.pk, "username": owner.username, "email": owner.email,
                "wallet_balance": str(wallet.available_balance if wallet else "0.00"),
                "major_account_count": MajorAccount.objects.filter(owner=owner).count(),
                "is_active": owner.is_active,
            })
        return Response({"owners": results})

    def post(self, request):
        if not is_platform_admin(request.user):
            return Response({"detail": "Platform administrator access is required."}, status=403)
        username = request.data.get("username")
        email = request.data.get("email", "")
        if not isinstance(username, str) or not username.strip() or len(username.strip()) > 150:
            return Response({"detail": "A valid Owner username is required."}, status=400)
        username = username.strip()
        if User.objects.filter(username__iexact=username).exists():
            return Response({"detail": "That username is already in use."}, status=409)
        if not isinstance(email, str) or len(email) > 254:
            return Response({"detail": "Email must be text of at most 254 characters."}, status=400)
        temporary_password = None
        owner = None
        for _ in range(10):
            candidate = generate_temporary_password()
            candidate_owner = User(username=username, email=email.strip(), role=User.Role.MAJOR_OWNER, is_active=True, must_change_password=True)
            candidate_owner.set_password(candidate)
            try:
                password_validation.validate_password(candidate, user=candidate_owner)
                owner, temporary_password = candidate_owner, candidate
                break
            except DjangoValidationError:
                continue
        if owner is None:
            return Response({"detail": "Could not generate a valid temporary password. Please retry."}, status=500)
        try:
            with transaction.atomic():
                owner.save()
                Wallet.objects.create(owner=owner)
        except IntegrityError:
            return Response({"detail": "The Owner could not be created because of a conflicting record."}, status=409)
        return Response({
            "detail": "Owner account created independently. No Major Account was created.",
            "owner": {"id": owner.pk, "username": owner.username, "email": owner.email, "wallet_balance": "0.00", "major_account_count": 0, "is_active": owner.is_active},
            "temporary_password": temporary_password,
        }, status=201)


class PlatformMajorAccountListCreateView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def get(self, request):
        if not is_platform_admin(request.user):
            return Response(
                {"detail": "Platform administrator access is required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        accounts = MajorAccount.objects.select_related("owner").order_by("name")
        results = []

        for account in accounts:
            wallet = Wallet.objects.filter(major_account=account).first()
            results.append({
                "id": str(account.id),
                "name": account.name,
                "account_code": str(account.account_code),
                "status": account.status,
                "owner_id": account.owner_id,
                "owner_username": account.owner.username,
                "owner_email": account.owner.email,
                "wallet_balance": str(
                    wallet.available_balance if wallet else "0.00"
                ),
                "created_at": account.created_at.isoformat(),
            })

        return Response({"accounts": results})

    def post(self, request):
        if not is_platform_admin(request.user):
            return Response({"detail": "Platform administrator access is required."}, status=403)
        return Response({"detail": "Create an Owner independently. Owners create their own Major Accounts."}, status=405)


class ResetMajorOwnerPasswordView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]

    def post(self, request, major_account_id):
        if not is_platform_admin(request.user):
            return Response(
                {"detail": "Platform administrator access is required."},
                status=status.HTTP_403_FORBIDDEN,
            )

        account = MajorAccount.objects.select_related("owner").filter(
            pk=major_account_id
        ).first()

        if account is None:
            return Response(
                {"detail": "Major account not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        owner = account.owner
        temporary_password = generate_temporary_password()

        try:
            password_validation.validate_password(
                temporary_password, user=owner
            )
        except DjangoValidationError:
            # A randomly generated password may match an owner's attributes.
            # Generate another one rather than weakening validation.
            for _ in range(5):
                temporary_password = generate_temporary_password()
                try:
                    password_validation.validate_password(
                        temporary_password, user=owner
                    )
                    break
                except DjangoValidationError:
                    continue
            else:
                return Response(
                    {"detail": "Could not generate a valid temporary password. Please retry."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

        owner.set_password(temporary_password)
        owner.must_change_password = True
        owner.save(update_fields=["password", "must_change_password"])

        return Response(
            {
                "detail": "Temporary password generated. The owner must change it at next login.",
                "owner_username": owner.username,
                "must_change_password": True,
                "temporary_password": temporary_password,
            },
            status=status.HTTP_200_OK,
        )
