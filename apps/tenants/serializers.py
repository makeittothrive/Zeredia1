import datetime
from decimal import Decimal

from rest_framework import serializers

from apps.properties.serializers import PropertyLiteSerializer
from apps.rooms.models import Room
from apps.rooms.serializers import YearMonthField

from .models import Tenant, TenantDiscountPeriod, TenantDocument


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

    class Meta:
        model = Room
        fields = ["id", "number", "floor", "room_type", "rent", "rent_term", "property"]


class BaseTenantSerializer(serializers.ModelSerializer):
    """Fields common to both the full and staff-restricted read serializers."""

    room = TenantRoomLiteSerializer(read_only=True)
    documents = serializers.SerializerMethodField()
    stay_days = serializers.SerializerMethodField()
    days_until_checkout = serializers.SerializerMethodField()
    outstanding = serializers.SerializerMethodField()

    def get_documents(self, obj):
        return [d.name for d in obj.documents.all()]

    def get_stay_days(self, obj):
        return obj.stay_days

    def get_outstanding(self, obj):
        """
        Powers the check-out confirmation's "OUTSTANDING BALANCE" warning
        (user guide s9): the total unpaid balance and number of unpaid
        invoices across *all* of this tenant's payments (rent + advance),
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
            collected = sum((t.amount for t in p.transactions.all()), Decimal("0"))
            bal = p.amount - collected
            if bal > 0:
                balance += bal
                count += 1
        return {"balance": balance, "count": count}

    def get_days_until_checkout(self, obj):
        return (obj.check_out - datetime.date.today()).days


class TenantSerializer(BaseTenantSerializer):
    """Full representation - super_admin only."""

    discount_periods = TenantDiscountPeriodSerializer(many=True, read_only=True)
    listed_rent = serializers.DecimalField(source="room.rent", max_digits=10, decimal_places=2, read_only=True)
    rent_discount = serializers.SerializerMethodField()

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
            "listed_rent",
            "rent_discount",
            "broker_name",
            "status",
            "documents",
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
            "full_name",
            "phone",
            "email",
            "check_in",
            "check_out",
            "broker_name",
            "status",
            "documents",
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
            "broker_name",
            "documents",
            "discount_periods",
        ]
        read_only_fields = ["id"]

    def validate(self, attrs):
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

        return attrs

    def create(self, validated_data):
        documents = validated_data.pop("documents", [])
        discount_periods = validated_data.pop("discount_periods", [])
        validated_data["status"] = Tenant.Status.PENDING_APPROVAL
        tenant = Tenant.objects.create(**validated_data)
        self._sync_documents(tenant, documents)
        self._sync_discount_periods(tenant, discount_periods)
        return tenant

    def update(self, instance, validated_data):
        documents = validated_data.pop("documents", None)
        discount_periods = validated_data.pop("discount_periods", None)
        # Status transitions only happen via approve/reject/check_out actions.
        validated_data.pop("status", None)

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

        for attr, value in validated_data.items():
            setattr(instance, attr, value)
        instance.full_clean(exclude=["room"])
        instance.save()
        if documents is not None:
            self._sync_documents(instance, documents)
        if discount_periods is not None:
            self._sync_discount_periods(instance, discount_periods)

        billing_changed = (
            instance.check_in != old_check_in
            or instance.check_out != old_check_out
            or instance.agreed_rent != old_agreed_rent
            or discount_periods is not None
        )
        # Only an already-approved (ACTIVE) tenancy has a rent schedule to
        # rebuild - a still-pending booking gets its schedule generated for
        # the first time on approve(), not here.
        if billing_changed and instance.status == Tenant.Status.ACTIVE:
            from .billing import sync_rent_schedule

            sync_rent_schedule(instance)

        return instance

    @staticmethod
    def _sync_documents(tenant, names):
        tenant.documents.all().delete()
        unique_names = list(dict.fromkeys(n.strip() for n in names if n and n.strip()))
        TenantDocument.objects.bulk_create([TenantDocument(tenant=tenant, name=n) for n in unique_names])

    @staticmethod
    def _sync_discount_periods(tenant, periods):
        tenant.discount_periods.all().delete()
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
        if request and request.user.is_super_admin:
            return TenantSerializer(instance, context=self.context).data
        return TenantStaffSerializer(instance, context=self.context).data