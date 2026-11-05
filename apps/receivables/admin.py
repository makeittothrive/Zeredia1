from django.contrib import admin

from .models import BadDebt, CustomIncome, CustomIncomeCategory, Payment, PaymentRecordEdit, PaymentTransaction


class PaymentTransactionInline(admin.TabularInline):
    model = PaymentTransaction
    extra = 0


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ("tenant", "type", "period_label", "amount", "due_date", "computed_status")
    list_filter = ("type",)
    search_fields = ("tenant__full_name", "period_label")
    inlines = [PaymentTransactionInline]

    @admin.display(description="Status")
    def computed_status(self, obj):
        return obj.computed_status


@admin.register(CustomIncomeCategory)
class CustomIncomeCategoryAdmin(admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)


@admin.register(CustomIncome)
class CustomIncomeAdmin(admin.ModelAdmin):
    list_display = ("category", "property", "amount", "method", "date")
    list_filter = ("category", "property", "method")



@admin.register(BadDebt)
class BadDebtAdmin(admin.ModelAdmin):
    list_display = ("payment", "amount", "date", "status", "recorded_by", "decided_by")
    list_filter = ("status",)
    search_fields = ("payment__tenant__full_name", "note")


@admin.register(PaymentRecordEdit)
class PaymentRecordEditAdmin(admin.ModelAdmin):
    list_display = ("payment", "edited_by", "reason", "created_at")
    search_fields = ("payment__tenant__full_name", "reason")
    readonly_fields = ("payment", "edited_by", "reason", "before", "after", "created_at")
