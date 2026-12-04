import re

from django.core.exceptions import ValidationError
from django.db import models

from apps.common.models import TimeStampedModel


def normalize_phone(raw):
    """
    Strips everything except a leading '+' and digits, so "050 123 4567",
    "050-123-4567" and "0501234567" all collapse to the same key. This is
    the identity key TenantProfile matches new bookings against - it is
    intentionally simple (no country-code reconciliation) so it stays
    predictable: two numbers that only differ in formatting always match,
    numbers that differ in digits never do.
    """
    if not raw:
        return ""
    raw = raw.strip()
    plus = "+" if raw.startswith("+") else ""
    return plus + re.sub(r"\D", "", raw)


def normalize_id_number(raw):
    """
    Match key for an ID document number (Emirates ID etc.): everything but
    letters and digits is dropped and letters are upper-cased, so
    "784-1990-1234567-1" and "784199012345671" are the same ID.
    """
    if not raw:
        return ""
    return re.sub(r"[^0-9A-Za-z]", "", raw).upper()


class TenantProfile(TimeStampedModel):
    """
    The real-world person, independent of any one stay. A Tenant (tenancy/
    booking) row is still created per stay, but every booking with the
    same phone number is linked to one TenantProfile - so re-booking the
    same person no longer creates an unrelated, disconnected record. This
    is the row to query for cross-stay reporting (lifetime value, repeat-
    tenant counts, etc.) via `profile.tenancies.all()`.

    A person is identified by phone number PLUS ID number (Emirates ID):
    `phone_key` (normalize_phone) and `id_key` (normalize_id_number) together
    are the match key, so different people who share one phone number get
    separate profiles. `phone` / `id_number` are kept as the latest
    human-entered display values, refreshed whenever a new booking for this
    person supplies them.
    """

    full_name = models.CharField(max_length=200)
    phone = models.CharField(max_length=32)
    phone_key = models.CharField(max_length=40, editable=False, db_index=True)
    id_key = models.CharField(max_length=64, editable=False, blank=True, default="")
    email = models.EmailField(blank=True)
    id_type = models.CharField(max_length=20, blank=True)
    id_number = models.CharField(max_length=64, blank=True)
    is_blacklisted = models.BooleanField(
        default=False,
        help_text="Blocks this person from having any new booking created against their phone number.",
    )
    blacklisted_reason = models.CharField(max_length=255, blank=True)
    blacklisted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "tenants_profile"
        ordering = ["full_name"]
        constraints = [
            models.UniqueConstraint(fields=["phone_key", "id_key"], name="uniq_profile_phone_id"),
        ]

    def save(self, *args, **kwargs):
        self.phone_key = normalize_phone(self.phone)
        self.id_key = normalize_id_number(self.id_number)
        if kwargs.get("update_fields") is not None:
            kwargs["update_fields"] = list(set(kwargs["update_fields"]) | {"phone_key", "id_key"})
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.full_name} ({self.phone})"

    @classmethod
    def get_or_create_for_phone(cls, *, phone, full_name="", email="", id_type="", id_number=""):
        """
        Looks up the profile for this phone number AND ID number (both by
        their normalized keys) and, if found, refreshes its display fields
        with any newly-supplied non-blank values. Creates a new profile when
        no match exists - so two different people sharing a phone number
        (different Emirates IDs) never end up on the same profile.
        """
        phone_key = normalize_phone(phone)
        id_key = normalize_id_number(id_number)
        profile = cls.objects.filter(phone_key=phone_key, id_key=id_key).first() if phone_key else None
        if profile is None:
            return cls.objects.create(
                full_name=full_name, phone=phone, email=email, id_type=id_type, id_number=id_number
            )

        changed = []
        for field, value in (
            ("full_name", full_name),
            ("phone", phone),
            ("email", email),
            ("id_type", id_type),
            ("id_number", id_number),
        ):
            if value and getattr(profile, field) != value:
                setattr(profile, field, value)
                changed.append(field)
        if changed:
            profile.save(update_fields=changed + ["updated_at"])
        return profile


class Tenant(TimeStampedModel):
    """
    A tenancy booking for a Room. Multiple tenants may share one Room
    (e.g. shared/bed-space rooms) - there is no uniqueness constraint on
    `room` alone.

    `profile` links this stay to the one TenantProfile row for this
    person (matched by phone number - see TenantProfile), so someone who
    checks out and books again later shares a single person-record across
    every stay instead of being treated as a new, disconnected tenant.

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
        REJECTED = "rejected", "Rejected"

    room = models.ForeignKey(
        "rooms.Room", on_delete=models.PROTECT, related_name="tenants"
    )
    profile = models.ForeignKey(
        TenantProfile,
        on_delete=models.PROTECT,
        related_name="tenancies",
        null=True,
        blank=True,
        help_text="The person this tenancy belongs to (matched/created by phone number).",
    )
    full_name = models.CharField(max_length=200)
    phone = models.CharField(max_length=32)
    email = models.EmailField(blank=True)
    id_type = models.CharField(max_length=20, choices=IdType.choices)
    id_number = models.CharField(max_length=64)
    check_in = models.DateField()
    check_out = models.DateField(
        null=True,
        blank=True,
        help_text=(
            "Optional. Not collected when a booking is created - added later via Edit. "
            "The rent invoice schedule is only generated once this is set."
        ),
    )
    advance_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    agreed_rent = models.DecimalField(
        max_digits=10, decimal_places=2, help_text="The negotiated rent - may differ from Room.rent (listed rent)."
    )
    first_month_rent = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=(
            "Optional override for the FIRST rent invoice of a monthly tenancy only. "
            "NULL = auto-calculated from agreed rent (prorated / discounted as usual). "
            "Every later month is unaffected and still uses agreed rent."
        ),
    )
    broker = models.ForeignKey(
        "brokers.Broker",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tenancies",
        help_text="Resolved from the broker name typed on this booking - see "
        "Broker.get_or_create_by_name(), called from TenantWriteSerializer.",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING_APPROVAL)
    rent_synced_through = models.DateField(
        null=True,
        blank=True,
        editable=False,
        help_text="Date up to which billing.sync_rent_schedule() last ran for this open-ended tenancy. "
        "Read views skip tenants already synced through the date they need.",
    )

    class Meta:
        db_table = "tenants_tenant"
        ordering = ["-check_in"]
        indexes = [
            models.Index(fields=["status", "check_out"], name="tenant_status_checkout_idx"),
            models.Index(fields=["check_in"], name="tenant_check_in_idx"),
        ]

    def clean(self):
        super().clean()
        if self.check_in and self.check_out and self.check_out < self.check_in:
            raise ValidationError({"check_out": "Check-out date must not be before check-in."})

    def __str__(self):
        return f"{self.full_name} - {self.room}"

    @property
    def stay_days(self):
        """Length of stay in days, or None while no check-out date is set."""
        if not self.check_out:
            return None
        return (self.check_out - self.check_in).days

    @property
    def listed_rent(self):
        return self.room.rent

    @property
    def commission_base_rent(self):
        """
        The amount broker commission is calculated on: the tenant's FIRST month
        rent, exactly as the first rent invoice is billed - after their discount
        schedule and, for a mid-month check-in, prorated to the end of that month.
        e.g. rent 1500 with a 500 discount in the first month -> 1000; the same
        tenant checking in on the 16th of a 30-day month -> 500.

        - If the admin set the First Month Rent override (e.g. a 2 Dec check-in
          auto-prorates to 1452 but the admin bills the full 1500), that value
          IS the first invoice, so commission is calculated on it too. Using the
          prorated figure here made the commission disagree with the invoice
          (145 instead of 150 at 10%).
        - What has been paid so far is never used: only the billed first-month
          amount counts, so partial payments never change the commission.
        - Non-monthly rooms (daily/weekly) keep using the agreed rent.

        Used by brokers_summary, the commission payment check and the tenant
        history modal so all three always agree.
        """
        # Local import: billing is a pure module that other tenant code imports.
        from .billing import MONTHLY, apply_first_month_override, generate_rent_periods, rent_changes_for

        if not self.room_id or self.room.rent_term != MONTHLY:
            return self.agreed_rent
        periods = apply_first_month_override(
            generate_rent_periods(
                self.check_in,
                self.check_out,
                self.agreed_rent,
                list(self.discount_periods.all()),
                rent_term=MONTHLY,
                # An open-ended tenancy only bills up to this date: check-in itself
                # is enough to produce the first month and nothing more.
                bill_through=self.check_in if self.check_out is None else None,
                rent_changes=rent_changes_for(self),
            ),
            self.first_month_rent,
            MONTHLY,
        )
        return periods[0].amount if periods else self.agreed_rent

    @property
    def rent_discount(self):
        return self.room.rent - self.agreed_rent

    @property
    def broker_name(self):
        """Read-only convenience accessor - the real data now lives on Tenant.broker (FK)."""
        return self.broker.name if self.broker_id else ""

    @property
    def broker_is_staff(self):
        """Read-only convenience accessor - mirrors Tenant.broker.is_staff."""
        return self.broker.is_staff if self.broker_id else False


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


class TenantDiscountPeriodHistory(TimeStampedModel):
    """
    Audit trail only - never shown in the app. Whenever a tenant's discount
    schedule is edited, every row that gets replaced or removed is copied
    here first, so the old rates/periods can still be looked up later
    (Django admin or SQL). Nothing in billing reads this table.
    """

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="discount_history")
    from_month = models.DateField()
    to_month = models.DateField()
    discounted_rent = models.DecimalField(max_digits=10, decimal_places=2)
    note = models.CharField(max_length=255, blank=True)
    original_created_at = models.DateTimeField(null=True, blank=True, help_text="When this discount row was first saved.")
    replaced_at = models.DateTimeField(auto_now_add=True)
    replaced_by = models.ForeignKey(
        "accounts.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        db_table = "tenants_discount_period_history"
        ordering = ["-replaced_at", "from_month"]

    def __str__(self):
        return f"{self.tenant} old discount {self.from_month:%b %Y}-{self.to_month:%b %Y} @ {self.discounted_rent}"


class TenantRoomShift(TimeStampedModel):
    """
    One room-to-room move of an active tenancy, inside the same property.

    Occupancy in this app is DERIVED from `Tenant.room` (see
    Room.get_effective_status), so completing a shift simply re-points the
    tenant at the new room: the old room has no active tenant any more
    (vacant) and the new one has (occupied). Invoices belong to the tenant,
    not the room, so billing carries on untouched.

    A shift dated in the future stays SCHEDULED - the tenant remains in the
    old room - and is applied automatically on/after its date by
    `shifts.apply_due_shifts()`. The listed-rent snapshots keep the record
    meaningful even if either room's rent changes later.
    """

    class Status(models.TextChoices):
        SCHEDULED = "scheduled", "Scheduled"
        COMPLETED = "completed", "Completed"
        CANCELLED = "cancelled", "Cancelled"

    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="room_shifts")
    from_room = models.ForeignKey("rooms.Room", on_delete=models.PROTECT, related_name="shifts_out")
    to_room = models.ForeignKey("rooms.Room", on_delete=models.PROTECT, related_name="shifts_in")
    shift_date = models.DateField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SCHEDULED)
    from_listed_rent = models.DecimalField(max_digits=10, decimal_places=2)
    to_listed_rent = models.DecimalField(max_digits=10, decimal_places=2)
    new_rent = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=(
            "Agreed rent from the shifting date onwards (the new room's listed rent). Rent periods that "
            "START on/after shift_date are billed at this rate. NULL on shifts made before rent changes "
            "were supported = billing unchanged."
        ),
    )
    discount_periods = models.JSONField(
        default=list,
        blank=True,
        help_text=(
            "Discount schedule on the NEW rent: [{from_month: 'YYYY-MM-01', to_month: 'YYYY-MM-01', "
            "discounted_rent: '1800', note: ''}]. Replaces the tenancy's own discount schedule for periods "
            "starting on/after shift_date."
        ),
    )
    shifted_by = models.ForeignKey(
        "accounts.User", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "tenants_room_shift"
        ordering = ["-shift_date", "-created_at"]
        constraints = [
            # A tenant can only have one pending move at a time.
            models.UniqueConstraint(
                fields=["tenant"],
                condition=models.Q(status="scheduled"),
                name="one_scheduled_shift_per_tenant",
            )
        ]

    def __str__(self):
        return f"{self.tenant} {self.from_room.number} -> {self.to_room.number} on {self.shift_date}"