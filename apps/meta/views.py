from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.brokers.models import Broker
from apps.expenses.models import ExpenseCategory
from apps.expenses.serializers import ExpenseCategorySerializer
from apps.properties.models import PropertyGroup, PropertyType
from apps.properties.serializers import PropertyGroupSerializer, PropertyTypeSerializer
from apps.receivables.models import CustomIncomeCategory, Payment
from apps.receivables.models import PaymentMethod as ReceivablePaymentMethod
from apps.receivables.serializers import CustomIncomeCategorySerializer
from apps.rooms.models import Room, RoomType
from apps.rooms.serializers import RoomTypeSerializer
from apps.tenants.models import Tenant, TenantDocument


def _choices(text_choices_cls):
    """Turns a Django TextChoices class into the [{value, label}, ...] shape the frontend expects."""
    return [{"id": value, "label": label} for value, label in text_choices_cls.choices]


class MetaView(APIView):
    """
    GET /api/v1/meta/

    Single aggregated payload of everything the frontend's dropdowns and
    status pills need: fixed enums (from each app's TextChoices) plus the
    real, admin-managed lookup tables (property groups/types, room types,
    expense categories, custom income categories). Mirrors the shape of
    the frontend's own utils/metaDefaults.js DEFAULT_META so the response
    can be dropped straight into `setMeta(prev => ({ ...prev, ...val }))`
    with no remapping on the frontend side.

    Read-only and intentionally has no query params - it's small, mostly
    static, and every authenticated user (super_admin or staff) sees the
    same thing, since none of this data is financial or property-scoped.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        document_type_values = (
            TenantDocument.objects.exclude(name="").order_by().values_list("name", flat=True).distinct()
        )

        payload = {
            # Fixed enums, straight from each app's TextChoices
            "roomTerms": _choices(Room.Term),
            "roomStatuses": _choices(Room.Status),
            "tenantStatuses": _choices(Tenant.Status),
            "idTypes": _choices(Tenant.IdType),
            "receivableTypes": _choices(Payment.Type),
            "paymentMethods": _choices(ReceivablePaymentMethod),
            "paymentStatuses": [
                {"id": "paid", "label": "Paid"},
                {"id": "partial", "label": "Partial"},
                {"id": "pending", "label": "Pending"},
                {"id": "overdue", "label": "Overdue"},
            ],
            "userRoles": _choices(User.Roles),
            # Real rows now (apps.brokers.models.Broker) - every name typed
            # on a booking, plus every staff member flagged as a broker,
            # both created/kept in sync automatically. See Broker.
            # `propertyId` is the staff-broker's assigned property (via
            # Broker.user.property - a staff user is scoped to exactly one
            # property, see accounts.User) - null for outside/free-text
            # brokers, which aren't tied to any property. The frontend uses
            # this to only offer a staff broker on a booking for their own
            # property, while outside brokers stay offered everywhere.
            "brokers": [
                {
                    "name": b.name,
                    "isStaff": b.is_staff,
                    "propertyId": b.user.property_id if b.is_staff and b.user_id else None,
                }
                for b in Broker.objects.select_related("user").all().order_by("name")
            ],
            # Free-text fields with no fixed choices - surfaced as the
            # distinct values already in use, so the frontend gets
            # sensible dropdown suggestions without a hardcoded list.
            "documentTypes": sorted(v for v in document_type_values if v),
            # Real, admin-managed lookup tables
            "propertyGroups": PropertyGroupSerializer(PropertyGroup.objects.all(), many=True).data,
            "propertyTypes": PropertyTypeSerializer(PropertyType.objects.all(), many=True).data,
            "roomTypes": RoomTypeSerializer(RoomType.objects.all(), many=True).data,
            "expenseCategories": ExpenseCategorySerializer(ExpenseCategory.objects.all(), many=True).data,
            "customIncomeCategories": CustomIncomeCategorySerializer(
                CustomIncomeCategory.objects.all(), many=True
            ).data,
        }

        return Response(payload)