from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework import serializers
from tenants.models import MajorAccountCredential

class MajorAccountLoginSerializer(serializers.Serializer):
    username = serializers.CharField(max_length=150)
    password = serializers.CharField(write_only=True, trim_whitespace=False)

    def validate(self, attrs):
        username = attrs["username"].strip()
        credential = MajorAccountCredential.objects.select_related(
            "major_account", "major_account__owner"
        ).filter(username__iexact=username, is_active=True).first()
        if (
            credential is None
            or not credential.check_password(attrs["password"])
            or credential.major_account.status != "ACTIVE"
            or not credential.major_account.owner.is_active
        ):
            raise serializers.ValidationError("Invalid Major Account username or password.")
        refresh = RefreshToken.for_user(credential.major_account.owner)
        refresh["principal_type"] = "MAJOR_ACCOUNT"
        refresh["major_account_id"] = str(credential.major_account_id)
        refresh["must_change_password"] = credential.must_change_password
        refresh["credential_version"] = credential.token_version
        refresh["major_account_name"] = credential.major_account.name
        return {
            "refresh": str(refresh),
            "access": str(refresh.access_token),
            "principal_type": "MAJOR_ACCOUNT",
            "major_account_id": str(credential.major_account_id),
            "major_account_name": credential.major_account.name,
            "must_change_password": credential.must_change_password,
        }
