from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.exceptions import AuthenticationFailed

class MajorAccountJWTAuthentication(JWTAuthentication):
    """Accept only JWTs issued for a Major Account principal."""
    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        user, token = result
        if token.get("principal_type") != "MAJOR_ACCOUNT":
            raise AuthenticationFailed("A Major Account login is required.")
        from tenants.models import MajorAccountCredential
        try:
            credential = MajorAccountCredential.objects.select_related(
                "major_account", "major_account__owner"
            ).get(major_account_id=token.get("major_account_id"), is_active=True)
        except MajorAccountCredential.DoesNotExist:
            raise AuthenticationFailed("Major Account credentials are inactive.")
        if token.get("credential_version") != credential.token_version:
            raise AuthenticationFailed("Major Account credentials have changed. Please log in again.")
        if credential.major_account.status != "ACTIVE" or not credential.major_account.owner.is_active:
            raise AuthenticationFailed("This Major Account is not active.")
        return credential.major_account.owner, credential
