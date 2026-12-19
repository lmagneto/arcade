from django.contrib.auth import password_validation
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction, IntegrityError
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.throttling import AnonRateThrottle
from rest_framework.response import Response
from rest_framework.views import APIView
from accounts.permissions import PasswordChangeComplete
from tenants.models import MajorAccount, MajorAccountCredential
from tenants.serializers import MajorAccountLoginSerializer
from tenants.authentication import MajorAccountJWTAuthentication
from wallets.models import Wallet

class MajorAccountLoginView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [AnonRateThrottle]
    def post(self, request):
        serializer = MajorAccountLoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        return Response(serializer.validated_data)

class OwnerMajorAccountCredentialsView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]
    def get(self, request):
        if getattr(request.user, "role", None) != "MAJOR_OWNER":
            return Response({"detail": "Major Account owner access is required."}, status=403)
        accounts = MajorAccount.objects.filter(owner=request.user).select_related("credentials").order_by("name")
        balances = dict(Wallet.objects.filter(major_account__owner=request.user).values_list("major_account_id", "available_balance"))
        return Response({"accounts": [{
            "id": str(a.id), "name": a.name, "status": a.status,
            "wallet_balance": str(balances.get(a.id, 0)),
            "username": a.credentials.username if hasattr(a, "credentials") else None,
            "credentials_configured": hasattr(a, "credentials"),
            "is_active": a.credentials.is_active if hasattr(a, "credentials") else False,
        } for a in accounts]})

    def post(self, request, major_account_id):
        if getattr(request.user, "role", None) != "MAJOR_OWNER":
            return Response({"detail": "Major Account owner access is required."}, status=403)
        username = request.data.get("username")
        password = request.data.get("password")
        if not isinstance(username, str) or not username.strip() or len(username.strip()) > 150:
            return Response({"detail": "A valid Major Account username is required."}, status=400)
        if not isinstance(password, str) or not password:
            return Response({"detail": "A password is required."}, status=400)
        account = MajorAccount.objects.filter(pk=major_account_id, owner=request.user).first()
        if account is None:
            return Response({"detail": "Major Account not found."}, status=404)
        try:
            password_validation.validate_password(password)
        except DjangoValidationError as exc:
            return Response({"detail": list(exc.messages)}, status=400)
        try:
            with transaction.atomic():
                if MajorAccountCredential.objects.filter(username__iexact=username.strip()).exclude(major_account=account).exists():
                    return Response({"detail": "That Major Account username is already in use."}, status=409)
                credential, _ = MajorAccountCredential.objects.select_for_update().get_or_create(
                    major_account=account, defaults={"username": username.strip()}
                )
                credential.username = username.strip()
                credential.set_password(password)
                credential.must_change_password = False
                credential.token_version += 1
                credential.is_active = True
                credential.save()
        except IntegrityError:
            return Response({"detail": "That Major Account username is already in use."}, status=409)
        return Response({"detail": "Major Account login credentials saved.", "username": credential.username}, status=200)

    def put(self, request, major_account_id):
        if getattr(request.user, "role", None) != "MAJOR_OWNER":
            return Response({"detail": "Major Account owner access is required."}, status=403)
        account = MajorAccount.objects.filter(pk=major_account_id, owner=request.user).first()
        if account is None:
            return Response({"detail": "Major Account not found."}, status=404)
        credential = MajorAccountCredential.objects.filter(major_account=account).first()
        if credential is None:
            return Response({"detail": "Major Account credentials have not been configured."}, status=404)
        password = request.data.get("password")
        if not isinstance(password, str) or not password:
            return Response({"detail": "A new password is required."}, status=400)
        try:
            password_validation.validate_password(password)
        except DjangoValidationError as exc:
            return Response({"detail": list(exc.messages)}, status=400)
        credential.set_password(password)
        credential.must_change_password = False
        credential.token_version += 1
        credential.save(update_fields=["password", "must_change_password", "token_version", "updated_at"])
        return Response({"detail": "Major Account password reset successfully."})

class OwnerCreateMajorAccountView(APIView):
    permission_classes = [IsAuthenticated, PasswordChangeComplete]
    def post(self, request):
        if getattr(request.user, "role", None) != "MAJOR_OWNER":
            return Response({"detail": "Major Account owner access is required."}, status=403)
        name = request.data.get("name")
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 150:
            return Response({"detail": "A Major Account name of at most 150 characters is required."}, status=400)
        with transaction.atomic():
            account = MajorAccount.objects.create(name=name.strip(), owner=request.user)
            from wallets.models import Wallet
            wallet = Wallet.objects.create(major_account=account)
            Wallet.objects.get_or_create(owner=request.user)
        return Response({
            "id": str(account.id), "name": account.name,
            "status": account.status, "wallet_balance": str(wallet.available_balance),
            "credentials_configured": False,
        }, status=201)


class MajorAccountChangePasswordView(APIView):
    authentication_classes = [MajorAccountJWTAuthentication]
    permission_classes = [IsAuthenticated]

    def post(self, request):
        credential = request.auth
        current_password = request.data.get("current_password")
        new_password = request.data.get("new_password")
        if not isinstance(current_password, str) or not current_password:
            return Response({"detail": "current_password is required."}, status=400)
        if not isinstance(new_password, str) or not new_password:
            return Response({"detail": "new_password is required."}, status=400)
        if not credential.check_password(current_password):
            return Response({"detail": "Current password is incorrect."}, status=400)
        try:
            password_validation.validate_password(new_password)
        except DjangoValidationError as exc:
            return Response({"detail": list(exc.messages)}, status=400)
        credential.set_password(new_password)
        credential.must_change_password = False
        credential.token_version += 1
        credential.save(update_fields=["password", "must_change_password", "token_version", "updated_at"])
        return Response({"detail": "Password changed successfully. Please sign in again.", "must_change_password": False}, status=200)
