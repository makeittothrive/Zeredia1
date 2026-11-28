import datetime

from rest_framework import serializers

from apps.properties.models import Property
from apps.properties.serializers import PropertyLiteSerializer

from .models import Room, RoomAsset, RoomDiscountPeriod, RoomType


class RoomTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = RoomType
        fields = ["id", "name"]


class YearMonthField(serializers.Field):
    """Accepts/returns 'YYYY-MM' strings, stores as the 1st of that month."""

    def to_internal_value(self, data):
        try:
            year, month = (int(part) for part in str(data).split("-"))
            return datetime.date(year, month, 1)
        except (ValueError, TypeError):
            raise serializers.ValidationError("Expected format 'YYYY-MM', e.g. '2026-05'.")

    def to_representation(self, value):
        return value.strftime("%Y-%m")


class RoomDiscountPeriodSerializer(serializers.ModelSerializer):
    from_month = YearMonthField()
    to_month = YearMonthField()

    class Meta:
        model = RoomDiscountPeriod
        fields = ["id", "from_month", "to_month", "discounted_rent", "note"]
        read_only_fields = ["id"]


class RoomAssetSerializer(serializers.ModelSerializer):
    class Meta:
        model = RoomAsset
        fields = ["id", "name", "order"]
        read_only_fields = ["id"]


class RoomSerializer(serializers.ModelSerializer):
    """Read-oriented serializer with nested property/assets/discount data."""

    property = PropertyLiteSerializer(read_only=True)
    property_id = serializers.PrimaryKeyRelatedField(
        source="property", queryset=Property.objects.all(), write_only=True
    )
    room_type = RoomTypeSerializer(read_only=True)
    room_type_id = serializers.PrimaryKeyRelatedField(
        source="room_type", queryset=RoomType.objects.all(), write_only=True
    )
    assets = serializers.SerializerMethodField()
    discount_periods = RoomDiscountPeriodSerializer(many=True, read_only=True)
    current_active_discount = serializers.SerializerMethodField()
    effective_status = serializers.SerializerMethodField()
    active_tenants = serializers.SerializerMethodField()
    incoming_shift = serializers.SerializerMethodField()
    is_available = serializers.SerializerMethodField()

    class Meta:
        model = Room
        fields = [
            "id",
            "property",
            "property_id",
            "number",
            "floor",
            "room_type",
            "room_type_id",
            "rent",
            "rent_term",
            "status",
            "effective_status",
            "active_tenants",
            "incoming_shift",
            "is_available",
            "assets",
            "discount_periods",
            "current_active_discount",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def get_assets(self, obj):
        return [a.name for a in obj.assets.all()]

    def get_effective_status(self, obj):
        return obj.get_effective_status()

    def get_active_tenants(self, obj):
        # Uses the `active_tenants_prefetched` list set up in RoomViewSet
        # when available, otherwise falls back to a direct query.
        from apps.tenants.models import Tenant

        tenants = getattr(obj, "active_tenants_prefetched", None)
        if tenants is None:
            tenants = obj.tenants.filter(status=Tenant.Status.ACTIVE)
        return [{"id": t.id, "name": t.full_name} for t in tenants]

    def get_is_available(self, obj):
        """
        Whether the New Booking form can offer this room: false only when it
        is blocked for good - an active tenant with no check-out date and no
        scheduled shift out, or an incoming scheduled shift whose tenant has
        no check-out date. Same rule as the property card's `available` count.
        """
        from apps.tenants.models import Tenant, TenantRoomShift

        tenants = getattr(obj, "active_tenants_prefetched", None)
        if tenants is None:
            tenants = obj.tenants.filter(status=Tenant.Status.ACTIVE)
        for t in tenants:
            if t.check_out is not None:
                continue
            shifts_out = getattr(t, "scheduled_shifts_out_prefetched", None)
            if shifts_out is None:
                shifts_out = t.room_shifts.filter(status=TenantRoomShift.Status.SCHEDULED)
            if not list(shifts_out):
                return False
        incoming = self.get_incoming_shift(obj)
        if incoming is not None and incoming["tenant_check_out"] is None:
            return False
        return True

    def get_incoming_shift(self, obj):
        """
        A scheduled room shift that will move a tenant INTO this room. Such a
        room is not really vacant (it is spoken for from the shifting date), so
        the frontend must not offer it for a new booking. Returns None when
        there is none; otherwise the shift that blocks the room the longest
        (a tenant with no check-out date blocks it indefinitely).
        """
        shifts = getattr(obj, "scheduled_shifts_in_prefetched", None)
        if shifts is None:
            from apps.tenants.models import TenantRoomShift

            shifts = obj.shifts_in.filter(status=TenantRoomShift.Status.SCHEDULED).select_related(
                "tenant", "from_room"
            )
        shifts = list(shifts)
        if not shifts:
            return None
        shift = max(
            shifts,
            key=lambda sh: (sh.tenant.check_out is None, sh.tenant.check_out or datetime.date.min),
        )
        return {
            "tenant": shift.tenant.full_name,
            "from_room": shift.from_room.number,
            "date": shift.shift_date.isoformat(),
            "tenant_check_out": shift.tenant.check_out.isoformat() if shift.tenant.check_out else None,
        }

    def get_current_active_discount(self, obj):
        today = datetime.date.today().replace(day=1)
        active = next(
            (d for d in obj.discount_periods.all() if d.from_month <= today <= d.to_month), None
        )
        if not active:
            return None
        return RoomDiscountPeriodSerializer(active).data


class RoomStatusSerializer(serializers.ModelSerializer):
    """Used only by the staff-facing set-status action - deliberately
    exposes nothing but `status`, and blocks setting 'occupied' directly
    since that's derived from active tenancies."""

    class Meta:
        model = Room
        fields = ["id", "status"]
        read_only_fields = ["id"]

    def validate_status(self, value):
        if value == Room.Status.OCCUPIED:
            raise serializers.ValidationError(
                "'occupied' is derived from active tenancies and cannot be set directly."
            )
        return value


class RoomWriteSerializer(serializers.ModelSerializer):
    """
    Accepts the same nested shape the frontend's Add/Edit Room modals build:
        {
          ...room fields...,
          "assets": ["King Bed", "AC", "Smart TV"],
          "discount_periods": [
             {"from_month": "2026-05", "to_month": "2026-07",
              "discounted_rent": "1500.00", "note": "Inaugural offer"}
          ]
        }
    Nested lists are fully replaced on every update (matches the frontend's
    editor, which always resubmits the whole schedule/asset list).
    """

    assets = serializers.ListField(child=serializers.CharField(max_length=100), required=False)
    discount_periods = RoomDiscountPeriodSerializer(many=True, required=False)

    class Meta:
        model = Room
        fields = [
            "id",
            "property",
            "number",
            "floor",
            "room_type",
            "rent",
            "rent_term",
            "status",
            "assets",
            "discount_periods",
        ]
        read_only_fields = ["id"]

    def create(self, validated_data):
        assets = validated_data.pop("assets", [])
        discount_periods = validated_data.pop("discount_periods", [])
        room = Room.objects.create(**validated_data)
        self._sync_assets(room, assets)
        self._sync_discount_periods(room, discount_periods)
        return room

    def update(self, instance, validated_data):
        assets = validated_data.pop("assets", None)
        discount_periods = validated_data.pop("discount_periods", None)
        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.save()
        if assets is not None:
            self._sync_assets(instance, assets)
        if discount_periods is not None:
            self._sync_discount_periods(instance, discount_periods)
        return instance

    @staticmethod
    def _sync_assets(room, asset_names):
        room.assets.all().delete()
        # dict.fromkeys preserves first-seen order while dropping exact
        # duplicates/blanks, so a client accidentally submitting
        # ["AC", "AC"] no longer hits the unique(room, name) constraint.
        unique_names = list(dict.fromkeys(n.strip() for n in asset_names if n and n.strip()))
        RoomAsset.objects.bulk_create(
            [RoomAsset(room=room, name=name, order=i) for i, name in enumerate(unique_names)]
        )

    @staticmethod
    def _sync_discount_periods(room, periods):
        room.discount_periods.all().delete()
        RoomDiscountPeriod.objects.bulk_create(
            [
                RoomDiscountPeriod(
                    room=room,
                    from_month=p["from_month"],
                    to_month=p["to_month"],
                    discounted_rent=p["discounted_rent"],
                    note=p.get("note", ""),
                )
                for p in periods
            ]
        )

    def to_representation(self, instance):
        # Return the richer read serializer's shape after create/update.
        return RoomSerializer(instance, context=self.context).data