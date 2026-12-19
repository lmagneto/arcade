
from django.urls import path

from wallets.major_account_views import MajorAccountPrincipalView, MajorAccountPlayersView, MajorAccountPlayerTransferView, MajorAccountLedgerView
from wallets.owner_wallet_views import OwnerWalletView, OwnerMajorAccountTransferView, OwnerBetweenAccountsTransferView, PlatformOwnerFundingView, OwnerLedgerView
from wallets.views import (
    MajorAccountListView,
    PlayerSlotListView,
    PlayerCreditTransferView,
    MajorAccountCreditReturnView,
    PlatformCreditIssuanceView,
    PlatformCreditAllocationView,
    PlatformReserveView,
    PlatformTransactionHistoryView,
    MajorAccountTransactionHistoryView,
)

urlpatterns = [
    path('major-account/me/', MajorAccountPrincipalView.as_view(), name='major-account-me'),
    path('major-account/players/', MajorAccountPlayersView.as_view(), name='major-account-players-self'),
    path('major-account/players/<uuid:player_slot_id>/transfer/', MajorAccountPlayerTransferView.as_view(), name='major-account-player-transfer-self'),
    path('major-account/transactions/', MajorAccountLedgerView.as_view(), name='major-account-transactions-self'),
    path('owner/wallet/', OwnerWalletView.as_view(), name='owner-wallet'),
    path('owner/transactions/', OwnerLedgerView.as_view(), name='owner-transactions'),
    path('owner/wallet/allocate/', OwnerMajorAccountTransferView.as_view(), name='owner-major-account-allocation'),
    path('owner/accounts/transfer/', OwnerBetweenAccountsTransferView.as_view(), name='owner-major-account-transfer'),
    path('platform/owners/fund/', PlatformOwnerFundingView.as_view(), name='platform-owner-funding'),
    path(
        "major-accounts/",
        MajorAccountListView.as_view(),
        name="major-account-list",
    ),
    path(
        "major-accounts/<uuid:major_account_id>/players/",
        PlayerSlotListView.as_view(),
        name="major-account-players",
    ),
    path(
        "major-accounts/<uuid:major_account_id>/players/<uuid:player_slot_id>/transfer/",
        PlayerCreditTransferView.as_view(),
        name="player-credit-transfer",
    ),

path(
    "major-accounts/<uuid:major_account_id>/return/",
    MajorAccountCreditReturnView.as_view(),
    name="major-account-credit-return",
),
    path(
        "platform/issue/",
        PlatformCreditIssuanceView.as_view(),
        name="platform-credit-issuance",
    ),

   path(
        "platform/allocate/",
        PlatformCreditAllocationView.as_view(),
        name="platform-credit-allocation",
   ),

   path(
    "platform/reserve/",
    PlatformReserveView.as_view(),
    name="platform-reserve",
   ),
   path(
    "platform/transactions/",
    PlatformTransactionHistoryView.as_view(),
    name="platform-transactions",
    ),

    path(
    "major-accounts/<uuid:major_account_id>/transactions/",
    MajorAccountTransactionHistoryView.as_view(),
    name="major-account-transactions",
),
]
