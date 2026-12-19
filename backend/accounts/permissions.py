from rest_framework.permissions import BasePermission


class PasswordChangeComplete(BasePermission):
    """
    Block ordinary API access until the authenticated principal completes
    any required password change. Owner and Major Account credentials are
    independent principals and must not inherit each other's password state.
    """

    message = "You must change your temporary password before continuing."

    def has_permission(self, request, view):
        user = request.user

        if not user or not user.is_authenticated:
            return False

        if getattr(view, "allow_password_change_required", False):
            return True

        auth = getattr(request, "auth", None)

        # Device credentials authenticate a DeviceInstallation rather
        # than a normal User.
        if auth is not None:
            from devices.models import DeviceInstallation

            if isinstance(auth, DeviceInstallation):
                return True

            # A Major Account login is independent of the owner's login.
            # Its own credential controls whether its principal must change
            # password; the owner's temporary-password flag is irrelevant.
            from tenants.models import MajorAccountCredential

            if isinstance(auth, MajorAccountCredential):
                return not auth.must_change_password

        return not getattr(user, "must_change_password", False)
