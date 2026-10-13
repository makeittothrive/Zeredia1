from django.contrib import admin

from .models import Tenant, TenantDiscountPeriod, TenantDiscountPeriodHistory, TenantDocument, TenantProfile


@admin.register(TenantProfile)
class TenantProfileAdmin(admin.ModelAdmin):
    list_display = ("full_name", "phone", "id_type", "id_number", "stay_count", "is_blacklisted")
    list_filter = ("is_blacklisted",)
    search_fields = ("full_name", "phone", "id_number")

    def stay_count(self, obj):
        return obj.tenancies.count()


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


@admin.register(TenantDiscountPeriodHistory)
class TenantDiscountPeriodHistoryAdmin(admin.ModelAdmin):
    list_display = ("tenant", "from_month", "to_month", "discounted_rent", "replaced_at", "replaced_by")
    search_fields = ("tenant__full_name",)
    readonly_fields = [f.name for f in TenantDiscountPeriodHistory._meta.fields]

    def has_add_permission(self, request):
        return False