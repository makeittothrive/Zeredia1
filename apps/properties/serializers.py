from rest_framework import serializers

from .models import Property, PropertyGroup, PropertyType


class PropertyGroupSerializer(serializers.ModelSerializer):
    class Meta:
        model = PropertyGroup
        fields = ["id", "name", "code", "color_hex"]


class PropertyTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = PropertyType
        fields = ["id", "name"]


class PropertyLiteSerializer(serializers.ModelSerializer):
    """Minimal representation, safe to nest inside User/Room payloads."""

    group = PropertyGroupSerializer(read_only=True)
    property_type = PropertyTypeSerializer(read_only=True)

    class Meta:
        model = Property
        fields = ["id", "name", "group", "property_type"]


class PropertySerializer(serializers.ModelSerializer):
    """
    Full representation for list/retrieve. Room occupancy counts use the
    same effective-status logic as Room.get_effective_status() (via the
    shared `room_status_counts` helper) - an active tenant
    means occupied (even if flagged for maintenance), else maintenance if
    flagged, else vacant.
    """

    group = PropertyGroupSerializer(read_only=True)
    group_id = serializers.PrimaryKeyRelatedField(
        source="group", queryset=PropertyGroup.objects.all(), write_only=True, required=False, allow_null=True
    )
    property_type = PropertyTypeSerializer(read_only=True)
    property_type_id = serializers.PrimaryKeyRelatedField(
        source="property_type", queryset=PropertyType.objects.all(), write_only=True
    )
    room_stats = serializers.SerializerMethodField()
    active_tenant_count = serializers.SerializerMethodField()
    stats = serializers.SerializerMethodField()

    class Meta:
        model = Property
        fields = [
            "id",
            "name",
            "group",
            "group_id",
            "property_type",
            "property_type_id",
            "address",
            "city",
            "country",
            "is_active",
            "notes",
            "room_stats",
            "active_tenant_count",
            "stats",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]

    def get_room_stats(self, obj):
        from apps.rooms.services import room_status_counts

        return room_status_counts(obj.rooms.all())

    def get_active_tenant_count(self, obj):
        try:
            from apps.tenants.models import Tenant

            return Tenant.objects.filter(room__property_id=obj.id, status=Tenant.Status.ACTIVE).count()
        except LookupError:
            return 0

    def get_to_be_vacated_count(self, obj):
        """
        Rooms in this property whose active tenant has a check-out date
        set. No check-out date = the room is not going to be vacated.
        Counts distinct rooms (not tenants) so it lines up with the
        Occupied figure.
        """
        try:
            from apps.tenants.models import Tenant

            return (
                Tenant.objects.filter(
                    room__property_id=obj.id,
                    status=Tenant.Status.ACTIVE,
                    check_out__isnull=False,
                )
                .values("room_id")
                .distinct()
                .count()
            )
        except LookupError:
            return 0

    def get_available_count(self, obj):
        """
        Rooms in this property that the New Booking form offers, i.e. every
        room except those blocked for good: (a) an active tenant with no
        check-out date and no scheduled room shift out, or (b) an incoming
        scheduled shift whose tenant has no check-out date. Rooms that free
        up later (tenant has a check-out) still count as available to book.
        """
        try:
            from apps.tenants.models import Tenant, TenantRoomShift

            blocked = set(
                Tenant.objects.filter(
                    room__property_id=obj.id,
                    status=Tenant.Status.ACTIVE,
                    check_out__isnull=True,
                )
                .exclude(room_shifts__status=TenantRoomShift.Status.SCHEDULED)
                .values_list("room_id", flat=True)
            )
            blocked |= set(
                TenantRoomShift.objects.filter(
                    to_room__property_id=obj.id,
                    status=TenantRoomShift.Status.SCHEDULED,
                    tenant__check_out__isnull=True,
                ).values_list("to_room_id", flat=True)
            )
            return obj.rooms.exclude(pk__in=blocked).count()
        except LookupError:
            return 0

    def get_stats(self, obj):
        """
        The exact shape the frontend's Properties page cards read
        (`prop.stats.*` in pages/Properties.jsx) - occupied/vacant/
        maintenance/activeTenants for everyone, plus netIncome/
        advanceReturned for super_admin only (user guide s5: "Staff see
        only their own property, with the financial figure shown as
        restricted"). The two money fields are omitted rather than zeroed
        for staff, mirroring how apps.dashboard withholds `financials`
        entirely from non-admins, so a restricted figure never reaches a
        staff response even before the frontend's own RD/"restricted" UI
        would have hidden it.
        """
        counts = self.get_room_stats(obj)
        stats = {
            "occupied": counts["occupied"],
            "vacant": counts["vacant"],
            "maintenance": counts["maintenance"],
            "available": self.get_available_count(obj),
            "activeTenants": self.get_active_tenant_count(obj),
            "toBeVacated": self.get_to_be_vacated_count(obj),
        }

        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user is not None and getattr(user, "is_super_admin", False):
            from .services import property_net_income

            net_income, advance_returned = property_net_income(obj)
            stats["netIncome"] = net_income
            stats["advanceReturned"] = advance_returned

        return stats