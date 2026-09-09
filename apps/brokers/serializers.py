from rest_framework import serializers

from .models import BrokerPayment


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

            rate = BrokerSettings.get_rate()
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
