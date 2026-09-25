from rest_framework import serializers

from .models import BrokerPayment, BrokerSettings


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

    class Meta:
        model = BrokerPayment
        fields = ["id", "tenant", "brokerName", "tenantName", "amount", "date", "method", "created_at"]
        read_only_fields = ["id", "created_at"]

    def validate_amount(self, value):
        if value <= 0:
            raise serializers.ValidationError("Must be greater than zero.")
        return value

    def validate(self, attrs):
        # Block over-payment against the tenant's remaining commission
        # balance - mirrors PaymentViewSet.record_payment's balance check.
        tenant = attrs.get("tenant") or getattr(self.instance, "tenant", None)
        amount = attrs.get("amount")
        if tenant is not None and amount is not None:
            from django.db.models import Sum

            from .models import BrokerSettings

            rate = BrokerSettings.rate_for_tenant(tenant)
            commission = tenant.agreed_rent * rate
            already_paid = tenant.broker_payments.exclude(pk=getattr(self.instance, "pk", None)).aggregate(
                total=Sum("amount")
            )["total"] or 0
            remaining = commission - already_paid
            if amount > remaining:
                raise serializers.ValidationError(
                    {"amount": f"Exceeds the remaining commission balance of {remaining:.2f}."}
                )
        return attrs
