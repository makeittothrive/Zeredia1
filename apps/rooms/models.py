from django.core.exceptions import ValidationError
from django.db import models

from apps.common.models import TimeStampedModel


class RoomType(TimeStampedModel):
    """
    A room category (e.g. "Studio", "2 Bedroom", "Deluxe Studio"). Modeled
    as real data - listable and creatable via the API - exactly like
    apps.properties.PropertyType, rather than the free-text `room_type`
    field Room currently has, so a super_admin can manage the set of
    room types without a code change on either side.
    """

    name = models.CharField(max_length=100, unique=True)

    class Meta:
        db_table = "rooms_type"
        ordering = ["name"]
        verbose_name = "Room Type"

    def __str__(self):
        return self.name


class Room(TimeStampedModel):
    """
    A single lettable unit inside a Property.

    `status` is now a *manual* flag with only two meaningful values in
    practice: `vacant` and `maintenance`. Whether a room shows as
    "occupied" is *derived* from whether it has an active Tenant
    (`effective_status` below), mirroring the frontend's `effSt` helper -
    an active tenancy always takes priority over the
    maintenance flag. `Status.OCCUPIED` is kept in the choices for backward
    compatibility but should not normally be set directly; approving a
    tenant does not touch this field at all - `effective_status` picks it
    up automatically because the Tenant now exists.
    """

    class Term(models.TextChoices):
        DAILY = "daily", "Daily"
        WEEKLY = "weekly", "Weekly"
        MONTHLY = "monthly", "Monthly"

    class Status(models.TextChoices):
        VACANT = "vacant", "Vacant"
        OCCUPIED = "occupied", "Occupied"
        MAINTENANCE = "maintenance", "Maintenance"

    property = models.ForeignKey(
        "properties.Property", on_delete=models.CASCADE, related_name="rooms"
    )
    number = models.CharField(max_length=20, help_text="Room / unit number, e.g. '101'.")
    floor = models.IntegerField(default=1)
    room_type = models.ForeignKey(
        RoomType, on_delete=models.PROTECT, related_name="rooms"
    )
    rent = models.DecimalField(max_digits=10, decimal_places=2)
    rent_term = models.CharField(max_length=10, choices=Term.choices, default=Term.MONTHLY)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.VACANT)

    class Meta:
        db_table = "rooms_room"
        ordering = ["property", "floor", "number"]
        constraints = [
            models.UniqueConstraint(fields=["property", "number"], name="unique_room_number_per_property")
        ]

    def __str__(self):
        return f"{self.property.name} - Room {self.number}"

    def get_effective_status(self):
        """
        A room with an active (not yet checked-out) tenancy is always
        OCCUPIED, even if it also carries the manual maintenance flag.
        Otherwise it is MAINTENANCE if flagged, else VACANT.
        Local import avoids a circular dependency (tenants imports rooms).
        """
        from apps.tenants.models import Tenant

        prefetched = getattr(self, "active_tenants_prefetched", None)
        has_active = (
            bool(prefetched)
            if prefetched is not None
            else self.tenants.filter(status=Tenant.Status.ACTIVE).exists()
        )
        if has_active:
            return self.Status.OCCUPIED
        if self.status == self.Status.MAINTENANCE:
            return self.Status.MAINTENANCE
        return self.Status.VACANT


class RoomAsset(TimeStampedModel):
    """
    A furnishing/amenity attached to a room (e.g. 'King Bed', 'AC').
    Modeled as rows rather than a hardcoded list/enum so any asset name
    can be added without a code change.
    """

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="assets")
    name = models.CharField(max_length=100)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "rooms_asset"
        ordering = ["room", "order", "name"]
        constraints = [
            models.UniqueConstraint(fields=["room", "name"], name="unique_asset_name_per_room")
        ]

    def __str__(self):
        return f"{self.name} ({self.room})"


class RoomDiscountPeriod(TimeStampedModel):
    """
    An introductory/negotiated discount window for a room's *listed* rent,
    e.g. "May-Jul 2026 at AED 1,500/mo instead of AED 1,800/mo".
    """

    room = models.ForeignKey(Room, on_delete=models.CASCADE, related_name="discount_periods")
    from_month = models.DateField(help_text="Stored as the 1st of the starting month.")
    to_month = models.DateField(help_text="Stored as the 1st of the ending month.")
    discounted_rent = models.DecimalField(max_digits=10, decimal_places=2)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "rooms_discount_period"
        ordering = ["room", "from_month"]

    def clean(self):
        super().clean()
        if self.from_month and self.to_month and self.from_month > self.to_month:
            raise ValidationError({"to_month": "End month must not be before the start month."})

    def __str__(self):
        return f"{self.room} discount {self.from_month:%b %Y}-{self.to_month:%b %Y}"