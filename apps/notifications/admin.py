from django.contrib import admin

from .models import WhatsAppReminder


@admin.register(WhatsAppReminder)
class WhatsAppReminderAdmin(admin.ModelAdmin):
    list_display = ("payment", "due_date", "phone", "status", "attempts", "sent_at")
    list_filter = ("status", "due_date")
    search_fields = ("payment__tenant__full_name", "phone")
    readonly_fields = (
        "payment", "due_date", "phone", "status", "attempts",
        "sent_at", "provider_response", "error", "created_at", "updated_at",
    )

    def has_add_permission(self, request):
        return False
