from django.core.exceptions import ValidationError
from django.db import models

from apps.common.models import TimeStampedModel


class Tenant(TimeStampedModel):
    """
    A tenancy booking for a Room. Multiple tenants may share one Room
    (e.g. shared/bed-space rooms) - there is no uniqueness constraint on
    `room` alone.

    New tenants are always created with status=PENDING_APPROVAL (enforced
    in the write serializer, not here, so the admin/API can still be used
    to fix data). A super_admin then approves or rejects via the
    TenantViewSet's `approve`/`reject` actions. Approving does NOT touch
    Room.status - Room.get_effective_status() picks up the new active
    tenancy automatically.
    """

    class IdType(models.TextChoices):
        EMIRATES_ID = "emirates_id", "Emirates ID"
        PASSPORT = "passport", "Passport"
        DRIVING_LICENSE = "dl", "Driving License"
        VOTER_ID = "voter_id", "Voter ID"
        PAN = "pan", "PAN"

    class Status(models.TextChoices):
        PENDING_APPROVAL = "pending_approval", "Pending Approval"
        ACTIVE = "active", "Active"
        CHECKED_OUT = "checked_out", "Checked Out"

    room = models.ForeignKey(
        "rooms.Room", on_delete=models.PROTECT, related_name="tenants"
    )
    full_name = models.CharField(max_length=200)
    phone = models.CharField(max_length=32)
    email = models.EmailField(blank=True)
    id_type = models.CharField(max_length=20, choices=IdType.choices)
    id_number = models.CharField(max_length=64)
    check_in = models.DateField()
    check_out = models.DateField()
    advance_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    agreed_rent = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="The negotiated rent - may differ from Room.rent (listed rent)."
    )
    broker_name = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_APPROVAL)

    class Meta:
        db_table = "tenants_tenant"
        ordering = ["-check_in"]

    def clean(self):
        super().clean()
        if self.check_in and self.check_out and self.check_out < self.check_in:
            raise ValidationError({"check_out": "Check-out date must not be before check-in."})

    def __str__(self):
        return f"{self.full_name} - {self.room}"

    @property
    def stay_days(self):
        return (self.check_out - self.check_in).days

    @property
    def listed_rent(self):
        return self.room.rent

    @property
    def rent_discount(self):
        return self.room.rent - self.agreed_rent


class TenantDocument(TimeStampedModel):
    """
    A document type on file for a tenant (e.g. 'Emirates ID', 'Tenancy
    Contract'). Modeled as rows - same pattern as RoomAsset - so any
    document type can be recorded without a hardcoded list.
    """

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="documents")
    name = models.CharField(max_length=100)

    class Meta:
        db_table = "tenants_document"
        ordering = ["tenant", "name"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="unique_document_name_per_tenant")
        ]

    def __str__(self):
        return f"{self.name} ({self.tenant})"


class TenantDiscountPeriod(TimeStampedModel):
    """
    A tenant-specific discount window on top of their `agreed_rent`
    (mirrors RoomDiscountPeriod, but scoped to one tenancy rather than the
    room's listed rent - matches the frontend's per-tenant discount
    schedule editor).
    """

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="discount_periods")
    from_month = models.DateField(help_text="Stored as the 1st of the starting month.")
    to_month = models.DateField(help_text="Stored as the 1st of the ending month.")
    discounted_rent = models.DecimalField(max_digits=10, decimal_places=2)
    note = models.CharField(max_length=255, blank=True)

    class Meta:
        db_table = "tenants_discount_period"
        ordering = ["tenant", "from_month"]

    def clean(self):
        super().clean()
        if self.from_month and self.to_month and self.from_month > self.to_month:
            raise ValidationError({"to_month": "End month must not be before the start month."})

    def __str__(self):
        return f"{self.tenant} discount {self.from_month:%b %Y}-{self.to_month:%b %Y}"
