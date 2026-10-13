"""
Room shifting: moving an ACTIVE tenancy to another room of the SAME property.

Occupancy is derived from Tenant.room (see Room.get_effective_status), so
applying a shift just re-points the tenant at the new room - the old room
becomes vacant and the new one occupied with no other bookkeeping.
Invoices hang off the tenant, not the room.

The new room may have a DIFFERENT rent. The shift records `new_rent` (the new
room's listed rent) and an optional discount schedule on it; billing
(billing.rent_changes_for) then charges every rent period that STARTS on/after
the shifting date at that rent. Invoices already issued for earlier periods -
including the one for the month the shift happens in, if that period started
before the shifting date - are never re-priced. Only rooms with the SAME rent
term are offered: billing cycles (monthly up-front vs weekly/daily in arrears)
differ per term, and a term change mid-tenancy is not supported by the engine.

A shift dated today/earlier is applied immediately; a future-dated one is
stored as SCHEDULED and applied on its date by apply_due_shifts(), which is
called lazily on tenant/room reads and by the `apply_room_shifts`
management command (cron it daily for belt and braces). A scheduled shift is
already priced into the rent schedule from the moment it is created.
"""
import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.common.money import round_money
from apps.rooms.models import Room

from .models import Tenant, TenantRoomShift
from .billing import (
    RentChange,
    apply_first_month_override,
    generate_rent_periods,
    rent_changes_for,
    rent_in_effect,
    sync_rent_schedule,
)
from .serializers import ROOM_OCCUPIED_MESSAGE, room_is_occupied_for


def room_free_for_shift(room, tenant, shift_date, strict=False):
    """
    True when `room` can take `tenant` from `shift_date` onwards.

    strict=False (choosing / scheduling a shift): a tenant who is themselves
    scheduled to shift OUT of the room on or before `shift_date` no longer counts
    as living there, so a room that is about to be vacated can be chosen for a
    later date.
    strict=True (actually applying a due shift): only who is really in the room
    right now counts - the tenant moving out has to have been moved first.
    """
    if room.status == Room.Status.MAINTENANCE:
        return False

    # Same date-aware rule bookings use: every active tenant in the room
    # must have a check-out date (or outgoing shift) strictly before the shifting date.
    if room_is_occupied_for(
        room,
        shift_date,
        exclude_pk=tenant.pk,
        include_incoming_shifts=False,
        consider_outgoing_shifts=not strict,
    ):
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


def clean_discount_periods(raw, base_rent=None):
    """
    Validates the discount schedule posted with a shift ({from_month, to_month}
    as 'YYYY-MM', plus EITHER `discount_amount` or `discounted_rent`, note) and
    returns it in the JSON shape stored on TenantRoomShift (months as
    'YYYY-MM-01', `discounted_rent` = the rent actually CHARGED for those months).

    - `discount_amount` = AED taken OFF the new room's rent each month. The charged
      rent is computed here from `base_rent` (the new room's real listed rent), so the
      result never depends on what the browser thought the rent was.
    - `discounted_rent` = the rent to charge, used as-is (older clients).
    """
    cleaned = []
    for item in raw or []:
        try:
            from_month = datetime.datetime.strptime(str(item["from_month"])[:7], "%Y-%m").date()
            to_month = datetime.datetime.strptime(str(item["to_month"])[:7], "%Y-%m").date()
            amount_raw = item.get("discount_amount")
            if amount_raw not in (None, ""):
                if base_rent is None:
                    raise ValueError("discount_amount needs the room's rent")
                discount = round_money(Decimal(str(amount_raw)))
                if discount < 0 or discount > base_rent:
                    raise ValidationError(
                        {"discount_periods": "A discount cannot be negative or more than the room's rent."}
                    )
                rent = round_money(Decimal(base_rent) - discount)
            else:
                rent = round_money(Decimal(str(item["discounted_rent"])))
        except (KeyError, ValueError, InvalidOperation, TypeError):
            raise ValidationError(
                {"discount_periods": "Each discount period needs from/to months and a valid discount."}
            )
        if from_month > to_month:
            raise ValidationError({"discount_periods": "A discount period's end month cannot be before its start month."})
        if rent < 0:
            raise ValidationError({"discount_periods": "Discounted rent cannot be negative."})
        cleaned.append(
            {
                "from_month": from_month.isoformat(),
                "to_month": to_month.isoformat(),
                "discounted_rent": str(rent),
                "note": str(item.get("note") or "")[:255],
            }
        )
    return cleaned


def _validate_shift(tenant, to_room, shift_date, today):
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


@transaction.atomic
def create_shift(tenant, to_room, shift_date, user=None, discount_periods=None):
    """
    Validates and records a shift; applies it right away if it is due. The new
    room's listed rent becomes the tenant's rent from `shift_date`, with the
    optional `discount_periods` on top (same editor/rules as a new booking).
    Re-builds the rent schedule so unpaid invoices from that date on use it.
    """
    tenant = Tenant.objects.select_for_update().select_related("room", "room__property").get(pk=tenant.pk)
    today = datetime.date.today()
    discounts = clean_discount_periods(discount_periods, base_rent=to_room.rent)

    _validate_shift(tenant, to_room, shift_date, today)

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
        new_rent=to_room.rent,
        discount_periods=discounts,
        shifted_by=user if getattr(user, "is_authenticated", False) else None,
    )
    if shift_date <= today:
        _apply(shift)
    # Price the move into the schedule now (also for a future-dated shift).
    sync_rent_schedule(tenant)
    return shift


def preview_shift(tenant, to_room, shift_date, discount_periods=None, limit=6):
    """
    What the tenant's rent looks like after a shift, without saving anything.
    Runs the same billing engine as the real schedule, once as it stands and
    once with the proposed shift added, and returns the upcoming periods
    (starting on/after the shifting date) side by side.
    """
    tenant = Tenant.objects.select_related("room", "room__property").get(pk=tenant.pk)
    discounts = clean_discount_periods(discount_periods, base_rent=to_room.rent)
    _validate_shift(tenant, to_room, shift_date, datetime.date.today())

    term = tenant.room.rent_term
    existing = rent_changes_for(tenant)
    proposed = existing + [
        RentChange(
            shift_date,
            to_room.rent,
            tuple(
                {
                    "from_month": datetime.date.fromisoformat(d["from_month"]),
                    "to_month": datetime.date.fromisoformat(d["to_month"]),
                    "discounted_rent": Decimal(d["discounted_rent"]),
                }
                for d in discounts
            ),
        )
    ]
    # Open-ended tenancies only bill up to a horizon; look a few cycles past the shift.
    bill_through = (shift_date + datetime.timedelta(days=180)) if tenant.check_out is None else None

    def build(changes):
        return apply_first_month_override(
            generate_rent_periods(
                tenant.check_in,
                tenant.check_out,
                tenant.agreed_rent,
                tenant.discount_periods.all(),
                rent_term=term,
                bill_through=bill_through,
                rent_changes=changes,
            ),
            tenant.first_month_rent,
            term,
        )

    old_by_start = {p.period_start: p for p in build(existing)}
    upcoming = [p for p in build(proposed) if p.period_start >= shift_date]

    current_rent = rent_in_effect(tenant, shift_date)
    return {
        "shift_date": shift_date.isoformat(),
        "rent_term": term,
        "current_rent": current_rent,
        "new_rent": to_room.rent,
        "difference": to_room.rent - current_rent,
        "effective_from": upcoming[0].period_start.isoformat() if upcoming else None,
        "periods": [
            {
                "label": p.label,
                "period_start": p.period_start.isoformat(),
                "due_date": p.due_date.isoformat(),
                "old_amount": old_by_start[p.period_start].amount if p.period_start in old_by_start else None,
                "amount": p.amount,
                "discounted": p.discounted,
                "prorated": p.prorated,
            }
            for p in upcoming[:limit]
        ],
        "has_more": len(upcoming) > limit,
    }


@transaction.atomic
def cancel_shift(tenant):
    tenant = Tenant.objects.select_for_update().get(pk=tenant.pk)
    shift = tenant.room_shifts.filter(status=TenantRoomShift.Status.SCHEDULED).first()
    if shift is None:
        raise ValidationError({"detail": "This tenant has no scheduled room shift."})
    shift.status = TenantRoomShift.Status.CANCELLED
    shift.cancelled_at = timezone.now()
    shift.save(update_fields=["status", "cancelled_at", "updated_at"])
    # Drop the cancelled move's rent from the schedule again.
    if tenant.status == Tenant.Status.ACTIVE:
        sync_rent_schedule(tenant)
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
    applied = 0
    # Several passes: when tenant A moves into the room tenant B is leaving (both
    # due), A can only go once B has moved, so keep going until a pass applies nothing.
    while True:
        done = _apply_due_shifts_pass(today)
        applied += done
        if done == 0:
            return applied


def _apply_due_shifts_pass(today):
    applied = 0
    due_ids = list(
        TenantRoomShift.objects.filter(status=TenantRoomShift.Status.SCHEDULED, shift_date__lte=today)
        .order_by("shift_date", "created_at")
        .values_list("pk", flat=True)
    )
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
            if not room_free_for_shift(shift.to_room, tenant, shift.shift_date, strict=True):
                continue  # still blocked (e.g. its occupant hasn't moved yet); retried
            _apply(shift)
            applied += 1
    return applied
