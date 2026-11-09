import datetime
from decimal import Decimal

from rest_framework import serializers

from apps.brokers.models import Broker
from apps.common.money import round_money
from apps.properties.serializers import PropertyLiteSerializer
from apps.rooms.models import Room
from apps.rooms.serializers import RoomTypeSerializer, YearMonthField

from apps.common.rbac import can_see_tenant_financials
from .models import Tenant, TenantDiscountPeriod, TenantDiscountPeriodHistory, TenantDocument, TenantProfile, TenantRoomShift, normalize_id_number, normalize_phone


ROOM_OCCUPIED_MESSAGE = "The room is occupied by another tenant."


def room_is_occupied_for(
    room, check_in, exclude_pk=None, include_incoming_shifts=True, consider_outgoing_shifts=True
):
    """
    True when `room` cannot take a booking starting on `check_in`.

    Every currently active tenant of the room is checked:
    - no check-out date -> the room is occupied indefinitely, so no booking;
    - check_in on or before their check-out date -> still occupied.
    A booking is only allowed when check_in is strictly after the check-out
    date of every active tenant in the room.

    A tenant with a SCHEDULED room shift out of this room stops living here on
    the shifting date, so their last day in the room is the day BEFORE it
    (or their check-out date, if that comes first). That frees the room for
    bookings starting on/after the shifting date even though the tenant has no
    check-out date. (shifts.py opts out of this - see consider_outgoing_shifts.)
    """
    active = Tenant.objects.filter(room=room, status=Tenant.Status.ACTIVE)
    if exclude_pk is not None:
        active = active.exclude(pk=exclude_pk)
    for other in active:
        last_day = other.check_out
        if consider_outgoing_shifts:
            outgoing = TenantRoomShift.objects.filter(
                tenant=other, from_room=room, status=TenantRoomShift.Status.SCHEDULED
            ).first()
            if outgoing is not None:
                day_before = outgoing.shift_date - datetime.timedelta(days=1)
                last_day = day_before if last_day is None else min(last_day, day_before)
        if last_day is None:
            return True
        if check_in is None or check_in <= last_day:
            return True

    # A tenant already scheduled to shift INTO this room has dibs on it: without
    # this a booking could take the room before the shifting date and the
    # shift would then never be able to apply. (Conservative, like the rule
    # above: it doesn't know when the new booking ends.) shifts.py does its own
    # precise overlap check and passes include_incoming_shifts=False.
    if include_incoming_shifts:
        incoming = TenantRoomShift.objects.filter(
            to_room=room, status=TenantRoomShift.Status.SCHEDULED
        ).select_related("tenant")
        if exclude_pk is not None:
            incoming = incoming.exclude(tenant_id=exclude_pk)
        for shift in incoming:
            end = shift.tenant.check_out
            if end is None or check_in is None or check_in <= end:
                return True
    return False


class TenantProfileSearchSerializer(serializers.ModelSerializer):
    """Typeahead result row - just enough to show a match and autofill a booking form."""

    stay_count = serializers.SerializerMethodField()

    class Meta:
        model = TenantProfile
        fields = [
            "id",
            "full_name",
            "phone",
            "email",
            "id_type",
            "id_number",
            "stay_count",
            "is_blacklisted",
            "blacklisted_reason",
        ]

    def get_stay_count(self, obj):
        return obj.tenancies.count()


class TenantDiscountPeriodSerializer(serializers.ModelSerializer):
    from_month = YearMonthField()
    to_month = YearMonthField()

    class Meta:
        model = TenantDiscountPeriod
        fields = ["id", "from_month", "to_month", "discounted_rent", "note"]
        read_only_fields = ["id"]


class TenantRoomLiteSerializer(serializers.ModelSerializer):
    """Nested room context shown inside a Tenant payload."""

    property = PropertyLiteSerializer(read_only=True)
    # Nested {id, name} instead of the bare FK id, so the UI can show the
    # room type's name ("Studio", "2 Bedroom"...) in the tenant modals.
    room_type = RoomTypeSerializer(read_only=True)

    class Meta:
        model = Room
        fields = ["id", "number", "floor", "room_type", "rent", "rent_term", "property"]


class TenantProfileLiteSerializer(serializers.ModelSerializer):
    """Identifies the person behind a tenancy, and how many stays they've had."""

    stay_count = serializers.SerializerMethodField()

    class Meta:
        model = TenantProfile
        fields = ["id", "full_name", "phone", "stay_count", "is_blacklisted", "blacklisted_reason"]

    def get_stay_count(self, obj):
        return obj.tenancies.count()


class TenantRoomShiftSerializer(serializers.ModelSerializer):
    """One room move in a tenant's history (shown in Tenant Details)."""

    from_room_id = serializers.UUIDField(source="from_room.id", read_only=True)
    from_room_number = serializers.CharField(source="from_room.number", read_only=True)
    from_room_floor = serializers.IntegerField(source="from_room.floor", read_only=True)
    to_room_id = serializers.UUIDField(source="to_room.id", read_only=True)
    to_room_number = serializers.CharField(source="to_room.number", read_only=True)
    to_room_floor = serializers.IntegerField(source="to_room.floor", read_only=True)
    property_name = serializers.CharField(source="to_room.property.name", read_only=True)
    shifted_by_name = serializers.SerializerMethodField()
    # Stored as 'YYYY-MM-01'; sent as 'YYYY-MM' like every other discount period.
    discount_periods = serializers.SerializerMethodField()

    class Meta:
        model = TenantRoomShift
        fields = [
            "id",
            "status",
            "shift_date",
            "from_room_id",
            "from_room_number",
            "from_room_floor",
            "to_room_id",
            "to_room_number",
            "to_room_floor",
            "property_name",
            "from_listed_rent",
            "to_listed_rent",
            "new_rent",
            "discount_periods",
            "shifted_by_name",
            "created_at",
            "completed_at",
            "cancelled_at",
        ]
        read_only_fields = fields

    def get_discount_periods(self, obj):
        return [
            {
                "from_month": d["from_month"][:7],
                "to_month": d["to_month"][:7],
                "discounted_rent": d["discounted_rent"],
                "note": d.get("note", ""),
            }
            for d in (obj.discount_periods or [])
        ]

    def get_shifted_by_name(self, obj):
        user = obj.shifted_by
        if user is None:
            return ""
        return user.get_full_name() or user.get_username()


class BaseTenantSerializer(serializers.ModelSerializer):
    """Fields common to both the full and staff-restricted read serializers."""

    room = TenantRoomLiteSerializer(read_only=True)
    profile = TenantProfileLiteSerializer(read_only=True)
    documents = serializers.SerializerMethodField()
    room_shifts = serializers.SerializerMethodField()
    stay_days = serializers.SerializerMethodField()
    days_until_checkout = serializers.SerializerMethodField()
    outstanding = serializers.SerializerMethodField()

    def get_documents(self, obj):
        return [d.name for d in obj.documents.all()]

    def get_room_shifts(self, obj):
        """Room move history, newest first (cancelled moves are noise, so they're left out)."""
        shifts = [s for s in obj.room_shifts.all() if s.status != TenantRoomShift.Status.CANCELLED]
        shifts.sort(key=lambda s: (s.shift_date, s.created_at), reverse=True)
        return TenantRoomShiftSerializer(shifts, many=True).data

    def get_stay_days(self, obj):
        return obj.stay_days

    def get_outstanding(self, obj):
        """
        Powers the check-out confirmation's "OUTSTANDING BALANCE" warning
        (user guide s9): the total unpaid balance and number of unpaid
        rent invoices across this tenant's payments (advance is excluded),
        regardless of role, since Staff can check tenants out too and need
        the same warning Admin gets. This is a check-out safeguard, not
        one of the "restricted" financial figures (advance amount, ID,
        agreed rent) staff otherwise can't see - so it's exposed on both
        the full and staff-restricted serializers.

        Reads `p.transactions.all()` (not `Payment.balance`, which would
        re-query via `.aggregate()`) so it rides the queryset's
        `payments__transactions` prefetch instead of doing an unpaid
        query per payment.
        """
        balance = Decimal("0")
        count = 0
        for p in obj.payments.all():
            # Only unpaid RENT blocks check-out. The advance is deliberately
            # excluded: it may be recorded as e.g. 200 while the tenant only
            # gives 100, and that shortfall must never stop them leaving.
            if p.type != "rent":
                continue
            collected = sum((t.amount for t in p.transactions.all()), Decimal("0"))
            # Whole-number balance (see common.money.round_money) - same
            # rule as Payment.balance, so a leftover of a few fils never
            # counts as an unpaid invoice / blocks check-out. Approved bad
            # debt is written off, so it is no longer owed.
            bal = round_money(p.amount - collected - p.written_off_amount)
            if bal > 0:
                balance += bal
                count += 1
        return {"balance": balance, "count": count}

    def get_days_until_checkout(self, obj):
        if not obj.check_out:
            return None
        return (obj.check_out - datetime.date.today()).days


class TenantSerializer(BaseTenantSerializer):
    """Full representation - super_admin only."""

    discount_periods = TenantDiscountPeriodSerializer(many=True, read_only=True)
    listed_rent = serializers.DecimalField(source="room.rent", max_digits=10, decimal_places=2, read_only=True)
    rent_discount = serializers.SerializerMethodField()
    current_rent = serializers.SerializerMethodField()
    advance_returned = serializers.SerializerMethodField()
    advance_received = serializers.SerializerMethodField()
    advance_pending = serializers.SerializerMethodField()

    class Meta:
        model = Tenant
        fields = [
            "id",
            "room",
            "profile",
            "full_name",
            "phone",
            "email",
            "id_type",
            "id_number",
            "check_in",
            "check_out",
            "advance_amount",
            "advance_returned",
            "advance_received",
            "advance_pending",
            "agreed_rent",
            "first_month_rent",
            "listed_rent",
            "rent_discount",
            "current_rent",
            "broker_name",
            "broker_is_staff",
            "status",
            "documents",
            "room_shifts",
            "discount_periods",
            "stay_days",
            "days_until_checkout",
            "outstanding",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_rent_discount(self, obj):
        return obj.rent_discount

    def get_current_rent(self, obj):
        """Base rent in effect today: agreed rent, or the new room's rent once a shift has taken effect."""
        from .billing import rent_in_effect

        return rent_in_effect(obj, datetime.date.today())

    def get_advance_received(self, obj):
        """
        Advance (deposit) money actually received: approved collections
        against this tenant's ADVANCE invoice(s). Nothing recorded -> 0, and
        pending (unapproved) bank payments don't count yet. Reads the
        `payments__transactions` prefetch, so no extra query per tenant.
        """
        return sum(
            (
                t.amount
                for p in obj.payments.all()
                if p.type == "advance"
                for t in p.transactions.all()
                if t.approval_status == "approved"
            ),
            Decimal("0"),
        )

    def get_advance_pending(self, obj):
        """Advance paid by bank but not yet approved on the Reconciliation page."""
        return sum(
            (
                t.amount
                for p in obj.payments.all()
                if p.type == "advance"
                for t in p.transactions.all()
                if t.approval_status == "pending"
            ),
            Decimal("0"),
        )

    def get_advance_returned(self, obj):
        """
        Total deposit refunded to this tenant so far: the sum of their
        'Advance Return' expense entries. Reads `expense_entries.all()` (not
        a fresh aggregate) so it rides the queryset prefetch instead of
        firing one query per tenant. super_admin only - advance figures are
        restricted for staff, so TenantStaffSerializer never includes it.
        """
        return sum(
            (e.amount for e in obj.expense_entries.all() if e.category.is_advance_return),
            Decimal("0"),
        )


class TenantStaffSerializer(BaseTenantSerializer):
    """
    Restricted representation for staff: no ID document number/type, no
    advance/agreed-rent figures, no discount schedule - matches the
    frontend's "Restricted" pills on the Tenants page and tenant detail
    modal for non-super_admin users.
    """

    class Meta:
        model = Tenant
        fields = [
            "id",
            "room",
            "profile",
            "full_name",
            "phone",
            "email",
            "check_in",
            "check_out",
            "broker_name",
            "broker_is_staff",
            "status",
            "documents",
            "room_shifts",
            "stay_days",
            "days_until_checkout",
            "outstanding",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class TenantWriteSerializer(serializers.ModelSerializer):
    """
    Handles both super_admin and staff bookings. Staff are restricted (in
    the view) to rooms in their own property; every new tenant is forced
    to PENDING_APPROVAL regardless of what's posted, since only the
    dedicated `approve`/`reject`/`check_out` actions may change status.
    Duplicate-Emirates-ID guard mirrors the frontend's AddTenantModal
    check exactly.
    """

    documents = serializers.ListField(child=serializers.CharField(max_length=100), required=False)
    discount_periods = TenantDiscountPeriodSerializer(many=True, required=False)
    # Not a real model field any more (Tenant.broker is a FK to brokers.Broker) -
    # declared explicitly so it stays writable; resolved to a Broker row in
    # create()/update() via Broker.get_by_name() (lookup only - never creates).
    broker_name = serializers.CharField(max_length=200, required=False, allow_blank=True)

    class Meta:
        model = Tenant
        fields = [
            "id",
            "room",
            "full_name",
            "phone",
            "email",
            "id_type",
            "id_number",
            "check_in",
            "check_out",
            "advance_amount",
            "agreed_rent",
            "first_month_rent",
            "broker_name",
            "documents",
            "discount_periods",
        ]
        read_only_fields = ["id"]
        # Check-out is optional: it isn't collected on the create form and
        # is added later via Edit. Explicit here so the contract is obvious.
        # first_month_rent is optional too: null/omitted = auto-calculated.
        extra_kwargs = {
            "check_out": {"required": False, "allow_null": True},
            "first_month_rent": {"required": False, "allow_null": True},
        }

    def validate_first_month_rent(self, value):
        if value is not None and value < 0:
            raise serializers.ValidationError("First month rent cannot be negative.")
        return value

    def validate_broker_name(self, value):
        # Brokers are created only on the Brokers page; a booking may only
        # reference one that already exists.
        value = (value or "").strip()
        if not value:
            return ""
        broker = Broker.get_by_name(value)
        if broker is None:
            raise serializers.ValidationError(
                f'Broker "{value}" does not exist. Create it from the Brokers page first.'
            )
        return broker.name

    # The app works in whole dirhams (the UI rounds every amount), so
    # money entered here is stored as a whole number too.
    def validate_advance_amount(self, value):
        return round_money(value)

    def validate_agreed_rent(self, value):
        return round_money(value)

    def validate(self, attrs):
        # Advance (security deposit) is mandatory when a booking is created.
        # Edits are exempt so older tenants saved without one stay editable.
        if self.instance is None:
            advance = attrs.get("advance_amount")
            if advance is None or advance <= 0:
                raise serializers.ValidationError(
                    {"advance_amount": "Advance amount is required and must be greater than 0."}
                )
        check_in = attrs.get("check_in", getattr(self.instance, "check_in", None))
        check_out = attrs.get("check_out", getattr(self.instance, "check_out", None))
        if check_in and check_out and check_out < check_in:
            raise serializers.ValidationError({"check_out": "Check-out date must not be before check-in."})

        id_type = attrs.get("id_type", getattr(self.instance, "id_type", None))
        id_number = attrs.get("id_number", getattr(self.instance, "id_number", None))
        if id_type == Tenant.IdType.EMIRATES_ID and id_number:
            dup_qs = Tenant.objects.filter(
                id_type=Tenant.IdType.EMIRATES_ID,
                id_number=id_number,
                status__in=[Tenant.Status.PENDING_APPROVAL, Tenant.Status.ACTIVE],
            )
            if self.instance:
                dup_qs = dup_qs.exclude(pk=self.instance.pk)
            existing = dup_qs.first()
            if existing:
                raise serializers.ValidationError(
                    {
                        "id_number": (
                            f"Emirates ID already registered to {existing.full_name}. "
                            "Cannot book another room."
                        )
                    }
                )

        request = self.context.get("request")
        room = attrs.get("room", getattr(self.instance, "room", None))
        if request and room and not request.user.is_super_admin:
            if request.user.property_id != room.property_id:
                raise serializers.ValidationError({"room": "You may only book rooms in your own property."})

        # Occupancy: a room with an active tenant can only be booked for a
        # check-in date after that tenant's check-out date (and never while
        # they have no check-out date). Checked on create, and when a
        # still-pending booking's room or check-in date is changed.
        if room and check_in and (
            self.instance is None
            or (
                self.instance.status == Tenant.Status.PENDING_APPROVAL
                and (room != self.instance.room or check_in != self.instance.check_in)
            )
        ):
            if room_is_occupied_for(room, check_in, exclude_pk=getattr(self.instance, "pk", None)):
                raise serializers.ValidationError({"room": ROOM_OCCUPIED_MESSAGE})

        # Blacklist only blocks *new* bookings - editing an existing
        # tenancy (e.g. one already active before the person was
        # blacklisted) is untouched by this check.
        phone = attrs.get("phone")
        if self.instance is None and phone:
            blacklisted = TenantProfile.objects.filter(
                phone_key=normalize_phone(phone),
                id_key=normalize_id_number(attrs.get("id_number", "")),
                is_blacklisted=True,
            ).first()
            if blacklisted:
                reason = f" ({blacklisted.blacklisted_reason})" if blacklisted.blacklisted_reason else ""
                raise serializers.ValidationError(
                    {
                        "phone": (
                            f"{blacklisted.full_name or 'This tenant'} is blacklisted and cannot be booked"
                            f"{reason}."
                        )
                    }
                )

        return attrs

    def create(self, validated_data):
        documents = validated_data.pop("documents", [])
        discount_periods = validated_data.pop("discount_periods", [])
        validated_data["status"] = Tenant.Status.PENDING_APPROVAL
        # Looks up the existing Broker row for the selected name (validated
        # in validate_broker_name) - a booking never creates a broker.
        validated_data["broker"] = Broker.get_by_name(validated_data.pop("broker_name", ""))
        # Same phone -> same person: reuse their TenantProfile instead of
        # creating a new, disconnected one for every booking.
        validated_data["profile"] = TenantProfile.get_or_create_for_phone(
            phone=validated_data.get("phone", ""),
            full_name=validated_data.get("full_name", ""),
            email=validated_data.get("email", ""),
            id_type=validated_data.get("id_type", ""),
            id_number=validated_data.get("id_number", ""),
        )
        tenant = Tenant.objects.create(**validated_data)
        self._sync_documents(tenant, documents)
        self._sync_discount_periods(tenant, discount_periods)
        return tenant

    def update(self, instance, validated_data):
        documents = validated_data.pop("documents", None)
        discount_periods = validated_data.pop("discount_periods", None)
        # Status transitions only happen via approve/reject/check_out actions.
        validated_data.pop("status", None)

        # broker_name may or may not be part of this edit; only re-resolve
        # it when it actually is, so an edit that doesn't touch the broker
        # field never disturbs the Broker already on record.
        if "broker_name" in validated_data:
            validated_data["broker"] = Broker.get_by_name(validated_data.pop("broker_name"))

        # Snapshot the billing-relevant fields *before* they're overwritten,
        # so we can tell afterwards whether the rent schedule actually needs
        # rebuilding (user guide s8, "Changing dates later - extensions &
        # early check-outs"): editing an approved tenant's check-in,
        # check-out, or agreed rent must rebuild the schedule - it keeps
        # every month already paid untouched and re-creates the remaining
        # unpaid months for the new dates/rent/discounts.
        old_check_in = instance.check_in
        old_check_out = instance.check_out
        old_agreed_rent = instance.agreed_rent
        old_first_month_rent = instance.first_month_rent

        old_advance_amount = instance.advance_amount

        # The Advance invoice (a receivables Payment) is created once on
        # approval from advance_amount. Validate the new advance against it
        # up front so a rejected edit changes nothing.
        if (
            "advance_amount" in validated_data
            and instance.status == Tenant.Status.ACTIVE
            and validated_data["advance_amount"] != old_advance_amount
        ):
            self._check_advance_change(instance, validated_data["advance_amount"])

        # The first month's invoice can only be re-priced while nothing has
        # been collected against it - sync_rent_schedule() never touches an
        # invoice that already has money on it, so silently accepting the
        # change would make the saved value disagree with what's billed.
        if "first_month_rent" in validated_data and validated_data["first_month_rent"] != old_first_month_rent:
            from apps.receivables.models import Payment

            first_invoice = (
                instance.payments.filter(type=Payment.Type.RENT).order_by("period_start", "due_date").first()
            )
            if first_invoice is not None and (
                first_invoice.collected_amount > 0
                or first_invoice.bad_debts.exclude(status="rejected").exists()
            ):
                raise serializers.ValidationError(
                    {"first_month_rent": "First month rent can't be changed after a payment has been recorded against it."}
                )

        # If the phone number or ID number changed, re-resolve which person
        # this tenancy belongs to (same phone + ID rule as create()).
        new_phone = validated_data.get("phone", instance.phone)
        new_id_number = validated_data.get("id_number", instance.id_number)
        if (
            normalize_phone(new_phone) != normalize_phone(instance.phone)
            or normalize_id_number(new_id_number) != normalize_id_number(instance.id_number)
        ):
            validated_data["profile"] = TenantProfile.get_or_create_for_phone(
                phone=new_phone,
                full_name=validated_data.get("full_name", instance.full_name),
                email=validated_data.get("email", instance.email),
                id_type=validated_data.get("id_type", instance.id_type),
                id_number=validated_data.get("id_number", instance.id_number),
            )

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.full_clean(exclude=["room"])
        instance.save()
        if documents is not None:
            self._sync_documents(instance, documents)
        if discount_periods is not None:
            self._sync_discount_periods(instance, discount_periods)

        if instance.status == Tenant.Status.ACTIVE and instance.advance_amount != old_advance_amount:
            self._sync_advance_invoice(instance)

        billing_changed = (
            instance.check_in != old_check_in
            or instance.check_out != old_check_out
            or instance.agreed_rent != old_agreed_rent
            or instance.first_month_rent != old_first_month_rent
            or discount_periods is not None
        )
        # Only an already-approved (ACTIVE) tenancy has a rent schedule to
        # rebuild - a still-pending booking gets its schedule generated for
        # the first time on approve(), not here. This is also the path that
        # generates the schedule for a booking that was approved *without*
        # a check-out date: adding the date via Edit flips check_out from
        # None to a value, which counts as a billing change.
        if billing_changed and instance.status == Tenant.Status.ACTIVE:
            from .billing import sync_rent_schedule

            sync_rent_schedule(instance)

        return instance

    @staticmethod
    def _advance_invoice(tenant):
        from apps.receivables.models import Payment

        return tenant.payments.filter(type=Payment.Type.ADVANCE).order_by("due_date").first()

    def _check_advance_change(self, tenant, new_amount):
        invoice = self._advance_invoice(tenant)
        if invoice is None:
            return
        if invoice.bad_debts.exclude(status="rejected").exists():
            raise serializers.ValidationError(
                {"advance_amount": "Advance can't be changed because a bad debt is recorded against it."}
            )
        collected = invoice.collected_amount
        if new_amount < collected:
            raise serializers.ValidationError(
                {"advance_amount": f"Advance can't be less than the {collected} already collected against it."}
            )

    def _sync_advance_invoice(self, tenant):
        """Keep the Advance invoice in Receivables equal to the tenant's advance_amount."""
        from apps.receivables.models import Payment

        new_amount = round_money(tenant.advance_amount or 0)
        invoice = self._advance_invoice(tenant)
        if invoice is None:
            if new_amount > 0:
                Payment.objects.create(
                    tenant=tenant,
                    type=Payment.Type.ADVANCE,
                    amount=new_amount,
                    due_date=tenant.check_in,
                    period_label="Advance Payment",
                )
        elif new_amount == 0:
            if invoice.collected_amount == 0:
                invoice.delete()
        elif invoice.amount != new_amount:
            invoice.amount = new_amount
            invoice.save(update_fields=["amount", "updated_at"])

    @staticmethod
    def _sync_documents(tenant, names):
        tenant.documents.all().delete()
        unique_names = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
        TenantDocument.objects.bulk_create([TenantDocument(tenant=tenant, name=n) for n in unique_names])

    def _sync_discount_periods(self, tenant, periods):
        def key(from_month, to_month, rent, note):
            return (from_month, to_month, Decimal(str(rent)), note or "")

        old_rows = list(TenantDiscountPeriod.objects.filter(tenant=tenant))
        old_keys = sorted(key(r.from_month, r.to_month, r.discounted_rent, r.note) for r in old_rows)
        new_keys = sorted(
            key(p["from_month"], p["to_month"], p["discounted_rent"], p.get("note", "")) for p in periods
        )
        if old_keys == new_keys:
            return  # nothing changed - keep rows (and history) as they are

        # Keep the old schedule for the record before it is replaced.
        request = self.context.get("request")
        user = getattr(request, "user", None)
        TenantDiscountPeriodHistory.objects.bulk_create(
            [
                TenantDiscountPeriodHistory(
                    tenant=tenant,
                    from_month=r.from_month,
                    to_month=r.to_month,
                    discounted_rent=r.discounted_rent,
                    note=r.note,
                    original_created_at=r.created_at,
                    replaced_by=user if getattr(user, "is_authenticated", False) else None,
                )
                for r in old_rows
            ]
        )
        TenantDiscountPeriod.objects.filter(tenant=tenant).delete()
        # Drop the prefetched copy so anything reading tenant.discount_periods
        # afterwards (billing sync, the response) sees the new rows.
        getattr(tenant, "_prefetched_objects_cache", {}).pop("discount_periods", None)
        TenantDiscountPeriod.objects.bulk_create(
            [
                TenantDiscountPeriod(
                    tenant=tenant,
                    from_month=p["from_month"],
                    to_month=p["to_month"],
                    discounted_rent=p["discounted_rent"],
                    note=p.get("note", ""),
                )
                for p in periods
            ]
        )

    def to_representation(self, instance):
        request = self.context.get("request")
        if request and can_see_tenant_financials(request.user):
            return TenantSerializer(instance, context=self.context).data
        return TenantStaffSerializer(instance, context=self.context).data