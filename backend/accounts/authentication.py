from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework.exceptions import AuthenticationFailed

class OwnerUserJWTAuthentication(JWTAuthentication):
    """Reject Major Account-scoped tokens from ordinary user/owner APIs."""
    def authenticate(self, request):
        result = super().authenticate(request)
        if result is None:
            return None
        user, token = result
        if token.get("principal_type") == "MAJOR_ACCOUNT":
            raise AuthenticationFailed("This endpoint requires an owner or platform user login.")
        return user, token
