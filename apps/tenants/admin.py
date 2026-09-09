from django.contrib import admin

from .models import Tenant, TenantDiscountPeriod, TenantDocument


class TenantDocumentInline(admin.TabularInline):
    model = TenantDocument
    extra = 1


class TenantDiscountPeriodInline(admin.TabularInline):
    model = TenantDiscountPeriod
    extra = 0


@admin.register(Tenant)
class TenantAdmin(admin.ModelAdmin):
    list_display = ("full_name", "room", "status", "check_in", "check_out", "agreed_rent", "broker_name")
    list_filter = ("status", "id_type", "room__property")
    search_fields = ("full_name", "phone", "email", "id_number")
    inlines = [TenantDocumentInline, TenantDiscountPeriodInline]
