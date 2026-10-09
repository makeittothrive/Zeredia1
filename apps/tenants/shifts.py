"""
Room shifting: moving an ACTIVE tenancy to another room of the SAME property.

Occupancy is derived from Tenant.room (see Room.get_effective_status), so
applying a shift just re-points the tenant at the new room - the old room
becomes vacant and the new one occupied with no other bookkeeping.
Invoices hang off the tenant, not the room, so billing is untouched; that
is also why only rooms with the SAME rent term are offered (billing reads
the term from the tenant's current room, and a monthly -> weekly move
would silently change how the tenant is invoiced).

A shift dated today/earlier is applied immediately; a future-dated one is
stored as SCHEDULED and applied on its date by apply_due_shifts(), which is
called lazily on tenant/room reads and by the `apply_room_shifts`
management command (cron it daily for belt and braces).
"""
import datetime

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.rooms.models import Room

from .models import Tenant, TenantRoomShift
from .serializers import ROOM_OCCUPIED_MESSAGE, room_is_occupied_for


def room_free_for_shift(room, tenant, shift_date):
    """True when `room` can take `tenant` from `shift_date` onwards."""
    if room.status == Room.Status.MAINTENANCE:
        return False

    # Same date-aware rule bookings use: every active tenant in the room
    # must have a check-out date strictly before the shifting date.
    if room_is_occupied_for(room, shift_date, exclude_pk=tenant.pk, include_incoming_shifts=False):
        return False

    # Another tenant already scheduled to move into this room over an
    # overlapping period also blocks it.
    my_end = tenant.check_out
    incoming = TenantRoomShift.objects.filter(
        to_room=room, status=TenantRoomShift.Status.SCHEDULED
    ).exclude(tenant=tenant).select_related("tenant")
    for other in incoming:
        other_end = other.tenant.check_out
        starts_before_my_end = my_end is None or other.shift_date <= my_end
        ends_after_my_start = other_end is None or other_end >= shift_date
        if starts_before_my_end and ends_after_my_start:
            return False
    return True


def eligible_rooms(tenant, shift_date):
    """Rooms in the tenant's property (same rent term) that are vacant on `shift_date`."""
    current = tenant.room
    candidates = (
        Room.objects.filter(property_id=current.property_id, rent_term=current.rent_term)
        .exclude(pk=current.pk)
        .select_related("room_type")
        .order_by("floor", "number")
    )
    return [r for r in candidates if room_free_for_shift(r, tenant, shift_date)]


def _apply(shift):
    """Re-points the tenant at the shift's target room. Caller holds the tenant row lock."""
    tenant = shift.tenant
    tenant.room = shift.to_room
    tenant.save(update_fields=["room", "updated_at"])
    shift.status = TenantRoomShift.Status.COMPLETED
    shift.completed_at = timezone.now()
    shift.save(update_fields=["status", "completed_at", "updated_at"])


@transaction.atomic
def create_shift(tenant, to_room, shift_date, user=None):
    """Validates and records a shift; applies it right away if it is due."""
    tenant = Tenant.objects.select_for_update().select_related("room", "room__property").get(pk=tenant.pk)
    today = datetime.date.today()

    if tenant.status != Tenant.Status.ACTIVE:
        raise ValidationError({"detail": "Only active tenants can be shifted to another room."})
    if to_room.pk == tenant.room_id:
        raise ValidationError({"detail": "The tenant is already in this room."})
    if to_room.property_id != tenant.room.property_id:
        raise ValidationError({"detail": "A tenant can only be shifted to a room in the same property."})
    if to_room.rent_term != tenant.room.rent_term:
        raise ValidationError(
            {"detail": f"Only {tenant.room.rent_term} rooms are available for this tenant (same rent term as the current room)."}
        )
    if shift_date < today:
        raise ValidationError({"detail": "The shifting date cannot be in the past."})
    if shift_date < tenant.check_in:
        raise ValidationError({"detail": "The shifting date cannot be before the tenant's check-in date."})
    if tenant.check_out and shift_date > tenant.check_out:
        raise ValidationError({"detail": "The shifting date cannot be after the tenant's check-out date."})
    if tenant.room_shifts.filter(status=TenantRoomShift.Status.SCHEDULED).exists():
        raise ValidationError({"detail": "This tenant already has a scheduled room shift. Cancel it first."})

    # Lock the target room row so two simultaneous shifts can't both claim it.
    to_room = Room.objects.select_for_update().get(pk=to_room.pk)
    if not room_free_for_shift(to_room, tenant, shift_date):
        raise ValidationError({"detail": f"Room {to_room.number} is not vacant on {shift_date:%d %b %Y}. {ROOM_OCCUPIED_MESSAGE}"})

    shift = TenantRoomShift.objects.create(
        tenant=tenant,
        from_room=tenant.room,
        to_room=to_room,
        shift_date=shift_date,
        from_listed_rent=tenant.room.rent,
        to_listed_rent=to_room.rent,
        shifted_by=user if getattr(user, "is_authenticated", False) else None,
    )
    if shift_date <= today:
        _apply(shift)
    return shift


@transaction.atomic
def cancel_shift(tenant):
    tenant = Tenant.objects.select_for_update().get(pk=tenant.pk)
    shift = tenant.room_shifts.filter(status=TenantRoomShift.Status.SCHEDULED).first()
    if shift is None:
        raise ValidationError({"detail": "This tenant has no scheduled room shift."})
    shift.status = TenantRoomShift.Status.CANCELLED
    shift.cancelled_at = timezone.now()
    shift.save(update_fields=["status", "cancelled_at", "updated_at"])
    return shift


def apply_due_shifts(today=None):
    """
    Applies every SCHEDULED shift whose date has arrived. Cheap when there is
    nothing due (one indexed-ish exists query), so it is safe to call on
    every tenant/room read. A shift whose target room has since been taken,
    or whose tenant is no longer active, is left alone / cancelled rather
    than forced through. Returns the number of shifts applied.
    """
    today = today or datetime.date.today()
    due_ids = list(
        TenantRoomShift.objects.filter(status=TenantRoomShift.Status.SCHEDULED, shift_date__lte=today)
        .order_by("shift_date")
        .values_list("pk", flat=True)
    )
    applied = 0
    for pk in due_ids:
        with transaction.atomic():
            shift = (
                TenantRoomShift.objects.select_for_update()
                .select_related("tenant", "to_room", "from_room")
                .filter(pk=pk, status=TenantRoomShift.Status.SCHEDULED)
                .first()
            )
            if shift is None:
                continue
            tenant = Tenant.objects.select_for_update().get(pk=shift.tenant_id)
            shift.tenant = tenant
            if tenant.status != Tenant.Status.ACTIVE:
                # Checked out before the move happened - nothing to shift.
                shift.status = TenantRoomShift.Status.CANCELLED
                shift.cancelled_at = timezone.now()
                shift.save(update_fields=["status", "cancelled_at", "updated_at"])
                continue
            if tenant.room_id == shift.to_room_id:
                continue
            if not room_free_for_shift(shift.to_room, tenant, shift.shift_date):
                continue  # still blocked; retried on the next read
            _apply(shift)
            applied += 1
    return applied
