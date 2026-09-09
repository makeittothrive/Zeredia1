from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated

from apps.common.permissions import IsSuperAdminOrReadOnly

from .models import Property, PropertyGroup, PropertyType
from .serializers import PropertyGroupSerializer, PropertySerializer, PropertyTypeSerializer


class PropertyGroupViewSet(viewsets.ModelViewSet):
    """CRUD for portfolio groups (e.g. 'Al Hilal', 'Zeredia'). Super-admin only writes."""

    queryset = PropertyGroup.objects.all()
    serializer_class = PropertyGroupSerializer
    permission_classes = [IsAuthenticated, IsSuperAdminOrReadOnly]
    search_fields = ["name", "code"]
    ordering_fields = ["name"]


class PropertyTypeViewSet(viewsets.ModelViewSet):
    """
    CRUD for property types (e.g. 'Residential', 'Luxury Stays').
    Everyone authenticated can list (to populate the frontend's Edit
    Property / Add Property dropdown); only super_admin can create/edit/
    delete a type.
    """

    queryset = PropertyType.objects.all()
    serializer_class = PropertyTypeSerializer
    permission_classes = [IsAuthenticated, IsSuperAdminOrReadOnly]
    search_fields = ["name"]
    ordering_fields = ["name"]


class PropertyViewSet(viewsets.ModelViewSet):
    """
    - super_admin: full CRUD across every property.
    - staff: read-only, and automatically scoped to their own property.
    """

    serializer_class = PropertySerializer
    permission_classes = [IsAuthenticated, IsSuperAdminOrReadOnly]
    filterset_fields = ["group", "property_type", "is_active"]
    search_fields = ["name", "city", "address"]
    ordering_fields = ["name", "created_at"]

    def get_queryset(self):
        qs = Property.objects.select_related("group", "property_type")
        user = self.request.user
        if user.is_super_admin:
            return qs
        return qs.filter(id=user.property_id) if user.property_id else qs.none()
