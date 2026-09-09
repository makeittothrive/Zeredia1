from django.contrib import admin

from .models import Room, RoomAsset, RoomDiscountPeriod, RoomType


@admin.register(RoomType)
class RoomTypeAdmin(admin.ModelAdmin):
    list_display = ("name",)
    search_fields = ("name",)


class RoomAssetInline(admin.TabularInline):
    model = RoomAsset
    extra = 1


class RoomDiscountPeriodInline(admin.TabularInline):
    model = RoomDiscountPeriod
    extra = 0


@admin.register(Room)
class RoomAdmin(admin.ModelAdmin):
    list_display = ("property", "number", "floor", "room_type", "rent", "rent_term", "status")
    list_filter = ("property", "status", "rent_term")
    search_fields = ("number", "room_type")
    inlines = [RoomAssetInline, RoomDiscountPeriodInline]
