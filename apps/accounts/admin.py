from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .models import User


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    list_display = ("username", "full_name_display", "role", "property", "is_broker", "is_active", "is_staff")
    list_filter = ("role", "is_broker", "is_active", "property")
    search_fields = ("username", "email", "first_name", "last_name")
    ordering = ("username",)

    fieldsets = DjangoUserAdmin.fieldsets + (
        ("Zeredia PMS", {"fields": ("role", "property", "phone", "is_broker")}),
    )
    add_fieldsets = DjangoUserAdmin.add_fieldsets + (
        ("Zeredia PMS", {"fields": ("role", "property", "phone", "is_broker")}),
    )

    @admin.display(description="Full name")
    def full_name_display(self, obj):
        return obj.get_full_name() or "\u2014"
