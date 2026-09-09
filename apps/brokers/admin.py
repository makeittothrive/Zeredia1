from django.contrib import admin

from .models import BrokerPayment, BrokerSettings


@admin.register(BrokerSettings)
class BrokerSettingsAdmin(admin.ModelAdmin):
    list_display = ("commission_rate",)

    def has_add_permission(self, request):
        # Singleton - only editing the existing row is allowed.
        return not BrokerSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BrokerPayment)
class BrokerPaymentAdmin(admin.ModelAdmin):
    list_display = ("tenant", "amount", "date", "method")
    list_filter = ("method", "date")
    search_fields = ("tenant__full_name", "tenant__broker_name")
