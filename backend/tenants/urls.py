from django.urls import path

from tenants.account_views import MajorAccountLoginView, MajorAccountChangePasswordView, OwnerMajorAccountCredentialsView, OwnerCreateMajorAccountView
from tenants.views import (
    PlatformMajorAccountListCreateView,
    PlatformOwnerListCreateView,
    ResetMajorOwnerPasswordView,
)

urlpatterns = [
    path('owners/', PlatformOwnerListCreateView.as_view(), name='platform-owner-list-create'),
    path('owner/major-accounts/create/', OwnerCreateMajorAccountView.as_view(), name='owner-create-major-account'),
    path('major-account/login/', MajorAccountLoginView.as_view(), name='major-account-login'),
    path('major-account/change-password/', MajorAccountChangePasswordView.as_view(), name='major-account-change-password'),
    path('owner/major-accounts/credentials/', OwnerMajorAccountCredentialsView.as_view(), name='owner-major-account-credentials'),
    path('owner/major-accounts/<uuid:major_account_id>/credentials/', OwnerMajorAccountCredentialsView.as_view(), name='owner-major-account-credential-detail'),
    path(
        "major-accounts/",
        PlatformMajorAccountListCreateView.as_view(),
        name="platform-major-accounts",
    ),
    path(
        "major-accounts/<uuid:major_account_id>/reset-password/",
        ResetMajorOwnerPasswordView.as_view(),
        name="reset-major-owner-password",
    ),
]