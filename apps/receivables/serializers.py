from rest_framework import serializers

from apps.common.approval import apply_approval_on_update, approval_fields_for
from apps.common.money import round_money
from apps.properties.models import Property
from apps.properties.serializers import PropertyLiteSerializer
from apps.tenants.models import Tenant
from apps.tenants.serializers import TenantRoomLiteSerializer

from .models import CustomIncome, CustomIncomeCategory, Payment, PaymentTransaction


class PaymentTenantLiteSerializer(serializers.ModelSerializer):
    """Minimal tenant context nested inside a Payment payload."""

    room = TenantRoomLiteSerializer(read_only=True)

    class Meta:
        model = Tenant
        fields = ["id", "full_name", "room"]


class PaymentTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentTransaction
        fields = ["id", "amount", "method", "date", "transaction_number", "approval_status", "created_at"]
        read_only_fields = ["id", "transaction_number", "approval_status", "created_at"]


class PaymentSerializer(serializers.ModelSerializer):
    """Read representation with computed collected_amount/balance/status - never stored, never stale."""

    tenant = PaymentTenantLiteSerializer(read_only=True)
    transactions = PaymentTransactionSerializer(many=True, read_only=True)
    collected_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    balance = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    # Accounts view: only admin-approved money counts; pending bank payments are reported separately.
    approved_collected_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    approved_balance = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    pending_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    # Bad debt: approved = written off the balance (not income); pending = awaiting admin approval.
    bad_debt_amount = serializers.DecimalField(source="written_off_amount", max_digits=10, decimal_places=2, read_only=True)
    pending_bad_debt_amount = serializers.DecimalField(max_digits=10, decimal_places=2, read_only=True)
    status = serializers.CharField(source="computed_status", read_only=True)

    class Meta:
        model = Payment
        fields = [
            "id",
            "tenant",
            "type",
            "amount",
            "due_date",
            "period_label",
            "transactions",
            "collected_amount",
            "balance",
            "approved_collected_amount",
            "approved_balance",
            "pending_amount",
            "bad_debt_amount",
            "pending_bad_debt_amount",
            "status",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class PaymentWriteSerializer(serializers.ModelSerializer):
    """
    Creates a new receivable line directly (e.g. next month's rent
    invoice). Transactions are never written here - use the
    `record-payment` / `record-by-room` actions instead.
    """

    class Meta:
        model = Payment
        fields = ["id", "tenant", "type", "amount", "due_date", "period_label"]
        read_only_fields = ["id"]

    def validate_amount(self, value):
        # Invoices are whole dirhams (see common.money.round_money).
        return round_money(value)

    def validate_tenant(self, tenant):
        # Staff are scoped to their own property (PaymentViewSet.get_queryset()
        # mirrors this for reads) - enforce the same boundary on writes, since
        # ScopedToOwnProperty's has_permission is permissive and create() never
        # hits the object-level check.
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user is not None and not user.is_super_admin and tenant.room.property_id != user.property_id:
            raise serializers.ValidationError("You can only create receivables for tenants in your own property.")
        return tenant

    def to_representation(self, instance):
        return PaymentSerializer(instance, context=self.context).data


class CustomIncomeCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = CustomIncomeCategory
        fields = ["id", "name"]


class CustomIncomeSerializer(serializers.ModelSerializer):
    property = PropertyLiteSerializer(read_only=True)
    property_id = serializers.PrimaryKeyRelatedField(
        source="property",
        queryset=Property.objects.all(),
        write_only=True,
        required=False,
        allow_null=True,
    )
    category = CustomIncomeCategorySerializer(read_only=True)
    category_id = serializers.PrimaryKeyRelatedField(
        source="category", queryset=CustomIncomeCategory.objects.all(), write_only=True
    )

    class Meta:
        model = CustomIncome
        fields = [
            "id",
            "property",
            "property_id",
            "category",
            "category_id",
            "amount",
            "note",
            "method",
            "date",
            "transaction_number",
            "approval_status",
            "approved_at",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "approval_status", "approved_at", "created_at", "updated_at"]

    def create(self, validated_data):
        # Bank income is pending until an admin approves it on the Reconciliation page.
        validated_data.update(
            approval_fields_for(validated_data.get("method"), validated_data.get("transaction_number", ""))
        )
        return super().create(validated_data)

    def update(self, instance, validated_data):
        return super().update(instance, apply_approval_on_update(instance, validated_data))

    def validate_property_id(self, property_obj):
        # Same staff-scoping rationale as PaymentWriteSerializer.validate_tenant().
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user is not None and not user.is_super_admin:
            if property_obj is None:
                raise serializers.ValidationError("Staff must specify their own property (company-wide entries are super-admin only).")
            if property_obj.id != user.property_id:
                raise serializers.ValidationError("You can only log custom income for your own property.")
        return property_obj