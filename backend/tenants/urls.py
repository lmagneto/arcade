from django.urls import path

from tenants.views import (
    OwnerMajorAccountListCreateView,
    OwnerMajorAccountStatusView,
    PlatformMajorAccountListView,
    PlatformOwnerAccountListCreateView,
    ResetMajorOwnerPasswordView,
    ResetOwnerAccountPasswordView,
)

urlpatterns = [
    # Platform administrator
    path(
        "owner-accounts/",
        PlatformOwnerAccountListCreateView.as_view(),
        name="platform-owner-accounts",
    ),
    path(
        "owner-accounts/<uuid:owner_account_id>/reset-password/",
        ResetOwnerAccountPasswordView.as_view(),
        name="reset-owner-account-password",
    ),
    path(
        "major-accounts/",
        PlatformMajorAccountListView.as_view(),
        name="platform-major-accounts",
    ),
    # Owner account
    path(
        "owner/major-accounts/",
        OwnerMajorAccountListCreateView.as_view(),
        name="owner-major-accounts",
    ),
    path(
        "owner/major-accounts/<uuid:major_account_id>/reset-password/",
        ResetMajorOwnerPasswordView.as_view(),
        name="reset-major-owner-password",
    ),
    path(
        "owner/major-accounts/<uuid:major_account_id>/status/",
        OwnerMajorAccountStatusView.as_view(),
        name="owner-major-account-status",
    ),
]
