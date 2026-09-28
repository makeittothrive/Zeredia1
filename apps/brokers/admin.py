from django.contrib import admin

from .models import Broker, BrokerPayment, BrokerSettings


@admin.register(Broker)
class BrokerAdmin(admin.ModelAdmin):
    list_display = ("name", "is_staff", "user")
    list_filter = ("is_staff",)
    search_fields = ("name", "user__username", "user__first_name", "user__last_name")


@admin.register(BrokerSettings)
class BrokerSettingsAdmin(admin.ModelAdmin):
    list_display = ("outside_broker_rate", "staff_long_stay_rate", "staff_short_stay_rate")

    def has_add_permission(self, request):
        # Singleton - only editing the existing row is allowed.
        return not BrokerSettings.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(BrokerPayment)
class BrokerPaymentAdmin(admin.ModelAdmin):
    list_display = ("tenant", "property", "amount", "date", "method")
    list_filter = ("method", "date", "property")
    search_fields = ("tenant__full_name", "tenant__broker__name")
