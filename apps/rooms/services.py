def room_status_counts(rooms_qs):
    """
    Given any Room queryset, returns occupancy counts using the same
    precedence as Room.get_effective_status(): "has an active tenant" =
    occupied (even if flagged for maintenance), else maintenance if
    flagged, else vacant.

    Local import of Tenant avoids a circular dependency at module load
    time (apps.tenants imports apps.rooms.models).
    """
    from .models import Room

    try:
        from apps.tenants.models import Tenant

        tenant_active_status = Tenant.Status.ACTIVE
    except (ImportError, LookupError):
        tenant_active_status = None

    total = rooms_qs.count()

    if tenant_active_status is not None:
        occupied_ids = set(
            rooms_qs.filter(tenants__status=tenant_active_status).values_list("pk", flat=True).distinct()
        )
    else:
        occupied_ids = set()
    occupied = len(occupied_ids)
    # Maintenance counts only rooms nobody is living in.
    maintenance = rooms_qs.filter(status=Room.Status.MAINTENANCE).exclude(pk__in=occupied_ids).count()

    vacant = max(total - maintenance - occupied, 0)

    return {
        "total_rooms": total,
        "occupied": occupied,
        "vacant": vacant,
        "maintenance": maintenance,
        "occupancy_rate": round((occupied / total) * 100, 1) if total else 0.0,
    }
