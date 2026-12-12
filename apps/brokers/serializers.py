from rest_framework import serializers

from apps.common.money import round_money
from apps.properties.models import Property
from apps.tenants.models import Tenant

from .models import Broker, BrokerPayment, BrokerSettings


class BrokerSerializer(serializers.ModelSerializer):
    """
    Create/list serializer for a real Broker row (apps.brokers.models.Broker),
    used by the Brokers page's "Create Broker" modal. Name is the only
    required field; `is_staff` ("Staff Broker") defaults to False and is
    the commission-rate condition BrokerSettings.rate_for_tenant() checks -
    it now lives here directly instead of being derived from any staff
    account.
    """

    isStaff = serializers.BooleanField(source="is_staff", required=False, default=False)

    class Meta:
        model = Broker
        fields = ["id", "name", "isStaff"]

    def validate_name(self, value):
        value = (value or "").strip()
        if not value:
            raise serializers.ValidationError("This field is required.")
        qs = Broker.objects.filter(name__iexact=value)
        if self.instance is not None:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError("A broker with this name already exists.")
        return value


class BrokerSettingsSerializer(serializers.ModelSerializer):
    outsideBrokerRate = serializers.DecimalField(source="outside_broker_rate", max_digits=5, decimal_places=4)
    staffLongStayRate = serializers.DecimalField(source="staff_long_stay_rate", max_digits=5, decimal_places=4)
    staffShortStayRate = serializers.DecimalField(source="staff_short_stay_rate", max_digits=5, decimal_places=4)

    class Meta:
        model = BrokerSettings
        fields = ["outsideBrokerRate", "staffLongStayRate", "staffShortStayRate"]

    def validate_outsideBrokerRate(self, value):
        return self._validate_rate(value)

    def validate_staffLongStayRate(self, value):
        return self._validate_rate(value)

    def validate_staffShortStayRate(self, value):
        return self._validate_rate(value)

    @staticmethod
    def _validate_rate(value):
        if value < 0 or value > 1:
            raise serializers.ValidationError("Must be between 0 and 1 (e.g. 0.10 = 10%).")
        return value


class BrokerPaymentSerializer(serializers.ModelSerializer):
    brokerName = serializers.CharField(source="tenant.broker_name", read_only=True)
    tenantName = serializers.CharField(source="tenant.full_name", read_only=True)
    # The property (e.g. the head-office property) this commission is paid
    # from - the mirrored expense is booked against it, not the tenant's room.
    property = serializers.PrimaryKeyRelatedField(queryset=Property.objects.all(), required=False, allow_null=True)
    propertyName = serializers.CharField(source="property.name", read_only=True, default=None)
    # Bank reference (bank payments only). It is stored on the mirrored Expense,
    # which is what the Reconciliation page lists and approves.
    transaction_number = serializers.CharField(required=False, allow_blank=True, max_length=100, write_only=True)
    approval_status = serializers.CharField(source="expense.approval_status", read_only=True, default=None)

    class Meta:
        model = BrokerPayment
        fields = [
            "id", "tenant", "brokerName", "tenantName", "property", "propertyName",
            "amount", "date", "method", "transaction_number", "approval_status", "created_at",
        ]
        read_only_fields = ["id", "created_at"]

    def create(self, validated_data):
        txn = validated_data.pop("transaction_number", "")
        instance = super().create(validated_data)
        instance._transaction_number = txn
        return instance

    def update(self, instance, validated_data):
        txn = validated_data.pop("transaction_number", None)
        instance = super().update(instance, validated_data)
        instance._transaction_number = txn
        return instance

    def validate_amount(self, value):
        # Amounts are stored as whole numbers (same rule as rent payments -
        # see common.money.round_money), so 3003.50 is saved as 3004.
        value = round_money(value)
        if value <= 0:
            raise serializers.ValidationError("Must be greater than zero.")
        return value

    def validate(self, attrs):
        # A new payment must say which property pays it. On update, omitting
        # `property` keeps whatever is already set (legacy rows may be null).
        if self.instance is None and attrs.get("property") is None:
            raise serializers.ValidationError({"property": "Select the property this commission is paid from."})
        if "property" in attrs and attrs["property"] is None and self.instance is not None:
            raise serializers.ValidationError({"property": "This field may not be null."})

        # Block over-payment against the tenant's remaining commission
        # balance - mirrors PaymentViewSet.record_payment's balance check.
        tenant = attrs.get("tenant") or getattr(self.instance, "tenant", None)
        amount = attrs.get("amount")
        if tenant is not None and tenant.status not in (Tenant.Status.ACTIVE, Tenant.Status.CHECKED_OUT):
            raise serializers.ValidationError(
                {"tenant": "Commission can only be paid for approved bookings."}
            )
        if tenant is not None and amount is not None:
            from django.db.models import Sum

            from .models import BrokerSettings

            rate = BrokerSettings.rate_for_tenant(tenant)
            # Whole-number commission, matching what brokers_summary shows.
            commission = round_money(tenant.commission_base_rent * rate)
            already_paid = tenant.broker_payments.exclude(pk=getattr(self.instance, "pk", None)).aggregate(
                total=Sum("amount")
            )["total"] or 0
            remaining = round_money(commission - already_paid)
            if amount > remaining:
                raise serializers.ValidationError(
                    {"amount": f"Exceeds the remaining commission balance of {remaining:,.0f}."}
                )
        return attrs