from django.contrib import admin

from .models import Expense, ExpenseCategory


@admin.register(ExpenseCategory)
class ExpenseCategoryAdmin(admin.ModelAdmin):
    list_display = ("name", "splits_across_properties", "is_advance_return")
    list_filter = ("splits_across_properties", "is_advance_return")
    search_fields = ("name",)


@admin.register(Expense)
class ExpenseAdmin(admin.ModelAdmin):
    list_display = ("category", "property", "amount", "method", "date", "vendor")
    list_filter = ("category", "property", "method")
    search_fields = ("description", "vendor")
    autocomplete_fields = ["tenant"]
