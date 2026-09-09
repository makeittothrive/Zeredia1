from django.contrib import admin

from .models import Property, PropertyGroup, PropertyType


@admin.register(PropertyGroup)
class PropertyGroupAdmin(admin.ModelAdmin):
    list_display = ("name", "code", "color_hex")
    search_fields = ("name", "code")


@admin.register(PropertyType)
class PropertyTypeAdmin(admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)


@admin.register(Property)
class PropertyAdmin(admin.ModelAdmin):
    list_display = ("name", "group", "property_type", "city", "is_active")
    list_filter = ("group", "property_type", "is_active")
    search_fields = ("name", "city", "address")
