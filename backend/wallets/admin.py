from .models import SubscriptionPayment
from django.contrib import admin

# Register your models here.


@admin.register(SubscriptionPayment)
class SubscriptionPaymentAdmin(admin.ModelAdmin):
    list_display = (
        "created_at", "owner_account", "fund_amount", "fee_amount",
        "status", "mpesa_receipt",
    )
    list_filter = ("status",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
