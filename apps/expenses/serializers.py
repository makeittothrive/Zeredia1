from rest_framework import serializers

from apps.common.approval import apply_approval_on_update, approval_fields_for
from apps.properties.models import Property
from apps.properties.serializers import PropertyLiteSerializer
from apps.tenants.models import Tenant

from .models import Expense, ExpenseCategory


class ExpenseCategorySerializer(serializers.ModelSerializer):
    class Meta:
        model = ExpenseCategory
        fields = ["id", "name", "splits_across_properties", "is_advance_return", "is_broker_commission"]


class ExpenseTenantLiteSerializer(serializers.ModelSerializer):
    """Minimal tenant context, only populated for 'Advance Return' entries."""

    class Meta:
        model = Tenant
        fields = ["id", "full_name"]


class ExpenseSerializer(serializers.ModelSerializer):
    """
    Single read/write serializer (matches the CustomIncome pattern) -
    nested `property`/`category`/`tenant` for reads, `*_id` write-only
    PK fields for writes, plus a `per_property_share` field that's only
    meaningful (non-null) for a company-wide category viewed unscoped -
    the Expenses page divides this by the active property count for
    display when a single property filter is applied.
    """

    property = PropertyLiteSerializer(read_only=True)
    property_id = serializers.PrimaryKeyRelatedField(
        source="property", queryset=Property.objects.all(), write_only=True, required=False, allow_null=True
    )
    category = ExpenseCategorySerializer(read_only=True)
    category_id = serializers.PrimaryKeyRelatedField(
        source="category", queryset=ExpenseCategory.objects.all(), write_only=True
    )
    tenant = ExpenseTenantLiteSerializer(read_only=True)
    tenant_id = serializers.PrimaryKeyRelatedField(
        source="tenant", queryset=Tenant.objects.all(), write_only=True, required=False, allow_null=True
    )
    per_property_share = serializers.SerializerMethodField()

    class Meta:
        model = Expense
        fields = [
            "id",
            "property",
            "property_id",
            "category",
            "category_id",
            "tenant",
            "tenant_id",
            "amount",
            "method",
            "description",
            "vendor",
            "date",
            "transaction_number",
            "approval_status",
            "approved_at",
            "per_property_share",
            "created_at",
            "updated_at",
        ]
        read_only_fields = ["id", "approval_status", "approved_at", "created_at", "updated_at"]

    def create(self, validated_data):
        # Bank expenses are pending until an admin approves them on the Reconciliation page.
        validated_data.update(
            approval_fields_for(validated_data.get("method"), validated_data.get("transaction_number", ""))
        )
        return super().create(validated_data)

    def update(self, instance, validated_data):
        return super().update(instance, apply_approval_on_update(instance, validated_data))

    def get_per_property_share(self, obj):
        if not obj.category.splits_across_properties:
            return None
        active_property_count = Property.objects.filter(is_active=True).count()
        return obj.get_per_property_share(active_property_count)

    def validate(self, attrs):
        category = attrs.get("category", getattr(self.instance, "category", None))
        property_ = attrs.get("property", getattr(self.instance, "property", None))
        tenant = attrs.get("tenant", getattr(self.instance, "tenant", None))
        amount = attrs.get("amount", getattr(self.instance, "amount", None))

        if category is not None:
            if category.splits_across_properties and property_ is not None:
                raise serializers.ValidationError(
                    {"property_id": "Company-wide categories (e.g. 'Common Expense') must not be tied to a single property."}
                )
            if not category.splits_across_properties and property_ is None:
                raise serializers.ValidationError({"property_id": "Property is required for this category."})
            if tenant is not None and not category.is_advance_return:
                raise serializers.ValidationError(
                    {"tenant_id": "Only 'Advance Return' category entries may be linked to a tenant."}
                )
            # New Advance Returns (or edits that clear the tenant) must name the tenant being refunded.
            if category.is_advance_return and tenant is None and (self.instance is None or "tenant" in attrs):
                raise serializers.ValidationError({"tenant_id": "Tenant is required for an Advance Return."})

        if amount is not None and amount <= 0:
            raise serializers.ValidationError({"amount": "Must be greater than zero."})

        # Staff are scoped to their own property (ExpenseViewSet.get_queryset()
        # mirrors this for reads) - enforce the same boundary on writes, since
        # ScopedToOwnProperty's has_permission is permissive and only the
        # object-level check (which create() never hits) blocks cross-property.
        request = self.context.get("request")
        user = getattr(request, "user", None)
        if user is not None and not user.is_super_admin:
            if category is not None and category.splits_across_properties:
                raise serializers.ValidationError(
                    {"category_id": "Only a super administrator can log a company-wide expense."}
                )
            if property_ is not None and property_.id != user.property_id:
                raise serializers.ValidationError({"property_id": "You can only log expenses for your own property."})
            if tenant is not None and tenant.room.property_id != user.property_id:
                raise serializers.ValidationError(
                    {"tenant_id": "You can only link expenses to tenants in your own property."}
                )

        return attrs
