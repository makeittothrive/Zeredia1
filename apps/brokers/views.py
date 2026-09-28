from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.permissions import IsSuperAdmin

from .models import Broker, BrokerPayment, BrokerSettings
from .serializers import BrokerPaymentSerializer, BrokerSerializer, BrokerSettingsSerializer
from .services import brokers_summary, sync_commission_expense


class BrokerViewSet(viewsets.ModelViewSet):
    """
    /api/v1/brokers/brokers/ - real Broker rows. Backs the Brokers page's
    "Create Broker" modal (name required, "Staff Broker" checkbox optional -
    see BrokerSerializer). Super-admin only, matching the rest of this app.
    """

    queryset = Broker.objects.all().order_by("name")
    serializer_class = BrokerSerializer
    permission_classes = [IsAuthenticated, IsSuperAdmin]


class BrokerSettingsView(APIView):
    """
    GET/PATCH /api/v1/brokers/settings/

    The singleton commission-rate row (BrokerSettings) used by
    BrokerSettings.rate_for_tenant() - lets a super_admin update the
    outside/staff commission rates from the Brokers page instead of the
    Django admin site.
    """

    permission_classes = [IsAuthenticated, IsSuperAdmin]

    def get(self, request):
        return Response(BrokerSettingsSerializer(BrokerSettings.get_settings()).data)

    def patch(self, request):
        settings = BrokerSettings.get_settings()
        serializer = BrokerSettingsSerializer(settings, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class BrokersSummaryView(APIView):
    """
    GET /api/v1/brokers/summary/?month=YYYY-MM

    One row per broker (brokers.Broker, grouped via Tenant.broker) with their
    commission totals and a per-tenant breakdown - every broker in the
    table is included, even ones with no tenancies yet. `month` only
    controls which tenants are flagged as "due this month" in the
    response - see services.brokers_summary() for the commission rules.
    """

    permission_classes = [IsAuthenticated, IsSuperAdmin]

    def get(self, request):
        month = request.query_params.get("month")
        return Response(brokers_summary(month=month))


class BrokerPaymentViewSet(viewsets.ModelViewSet):
    """
    Commission payouts to brokers, recorded against the tenant whose
    booking earned them. Super-admin only, matching the Brokers page's
    'broker.pay' gating on the frontend.

    Every create/update keeps a mirrored 'Broker Commission' Expense in
    sync (see services.sync_commission_expense) - user guide s12: "the
    system does two things at once - it logs the broker payment and
    automatically creates a matching Broker Commission expense". Deleting
    a payment here also removes its mirrored expense; deleting the
    expense from the Expenses page cascades back to remove the payment
    (BrokerPayment.expense is CASCADE) - either direction keeps the
    Brokers total and Net Income in agreement, matching "There is no
    separate delete on the Brokers page for this reason".
    """

    serializer_class = BrokerPaymentSerializer
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    filterset_fields = ["tenant"]
    ordering_fields = ["date", "amount", "created_at"]

    def get_queryset(self):
        return BrokerPayment.objects.select_related("tenant", "expense")

    def perform_create(self, serializer):
        payment = serializer.save()
        sync_commission_expense(payment)

    def perform_update(self, serializer):
        payment = serializer.save()
        sync_commission_expense(payment)

    def perform_destroy(self, instance):
        # expense.delete() cascades to delete `instance` too (CASCADE FK on
        # BrokerPayment.expense) - deleting the expense first, rather than
        # the payment first, keeps this a single ORM delete + collector
        # pass instead of two separate deletes.
        expense = instance.expense
        if expense is not None:
            expense.delete()
        else:
            instance.delete()
