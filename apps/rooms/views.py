from django.db.models import Prefetch
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.common.permissions import IsSuperAdminOrOwnPropertyStaff, IsSuperAdminOrReadOnly

from .models import Room, RoomType
from .serializers import RoomSerializer, RoomStatusSerializer, RoomTypeSerializer, RoomWriteSerializer


class RoomTypeViewSet(viewsets.ModelViewSet):
    """
    CRUD for room types (e.g. 'Studio', '2 Bedroom', 'Deluxe Studio').
    Everyone authenticated can list (to populate the frontend's Add/Edit
    Room dropdown); only super_admin can create/edit/delete a type.
    Mirrors apps.properties.PropertyTypeViewSet exactly.
    """

    queryset = RoomType.objects.all()
    serializer_class = RoomTypeSerializer
    permission_classes = [IsAuthenticated, IsSuperAdminOrReadOnly]
    search_fields = ["name"]
    ordering_fields = ["name"]


class RoomViewSet(viewsets.ModelViewSet):
    """
    - super_admin: full CRUD over every room, including rent/discounts.
    - staff: read-only on the main endpoints, automatically scoped to
      rooms in their own property, PLUS a narrow `status`-only write via
      the `set_status` action below (e.g. flagging maintenance).
    """

    permission_classes = [IsAuthenticated, IsSuperAdminOrReadOnly]
    filterset_fields = ["property", "status", "rent_term", "floor"]
    search_fields = ["number", "room_type__name"]
    ordering_fields = ["rent", "floor", "number", "created_at"]

    def get_queryset(self):
        from apps.tenants.models import Tenant, TenantRoomShift
        from apps.tenants.shifts import apply_due_shifts

        if self.action in ("list", "retrieve"):
            # Apply scheduled tenant room shifts that have come due, so the
            # occupied/vacant status shown here is current. No-op if none are due.
            apply_due_shifts()

        qs = Room.objects.select_related("property", "property__group").prefetch_related(
            "assets",
            "discount_periods",
            Prefetch(
                "tenants",
                queryset=Tenant.objects.filter(status=Tenant.Status.ACTIVE).prefetch_related(
                    Prefetch(
                        "room_shifts",
                        queryset=TenantRoomShift.objects.filter(status=TenantRoomShift.Status.SCHEDULED),
                        to_attr="scheduled_shifts_out_prefetched",
                    )
                ),
                to_attr="active_tenants_prefetched",
            ),
            Prefetch(
                "shifts_in",
                queryset=TenantRoomShift.objects.filter(
                    status=TenantRoomShift.Status.SCHEDULED
                ).select_related("tenant", "from_room"),
                to_attr="scheduled_shifts_in_prefetched",
            ),
        )
        user = self.request.user
        if user.is_super_admin:
            return qs
        return qs.filter(property_id=user.property_id) if user.property_id else qs.none()

    def get_serializer_class(self):
        if self.action in ("list", "retrieve"):
            return RoomSerializer
        return RoomWriteSerializer

    def get_permissions(self):
        if self.action == "set_status":
            return [IsAuthenticated(), IsSuperAdminOrOwnPropertyStaff()]
        return [IsAuthenticated(), IsSuperAdminOrReadOnly()]

    @action(detail=True, methods=["patch"], url_path="status")
    def set_status(self, request, pk=None):
        """Staff may flag/clear maintenance on rooms in their own property;
        super_admin may do this on any room. This is the only write staff
        get on Room - everything else (rent, assets, discounts, create,
        delete) stays super_admin-only."""
        room = self.get_object()
        serializer = RoomStatusSerializer(room, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(RoomSerializer(room, context=self.get_serializer_context()).data)