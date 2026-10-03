from django.db.models import Q, Sum
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.money import round_money
from apps.common.permissions import IsSuperAdmin, IsSuperAdminOrReadOnly, ScopedToOwnProperty
from apps.tenants.models import Tenant

from .models import Expense, ExpenseCategory
from .serializers import ExpenseCategorySerializer, ExpenseSerializer
from .services import expense_breakdown


class ExpenseCategoryViewSet(viewsets.ModelViewSet):
    """Expense categories (e.g. 'Electricity', 'Common Expense') are a
    shared lookup list, not property-scoped data - staff can read them
    (needed to fill the category dropdown when logging their own
    property's expenses) but only super_admin can add/rename/delete one."""

    queryset = ExpenseCategory.objects.all()
    serializer_class = ExpenseCategorySerializer
    permission_classes = [IsAuthenticated, IsSuperAdminOrReadOnly]
    search_fields = ["name"]
    ordering_fields = ["name"]


class ExpenseViewSet(viewsets.ModelViewSet):
    """
    Expense entries. Super_admin sees every property; staff are scoped to
    their own property's entries plus company-wide ("Common Expense")
    ones - mirrors the frontend's own `fp==="all" || e.p===fp ||
    e.isCommonExpense` filtering in pages/Expenses.jsx.

    Create/list/retrieve are open to both roles (staff log their own
    property's costs); delete is Admin-only (user guide s11/s15: "Delete
    (trash icon - Admin only)") - ScopedToOwnProperty alone only checks
    *whose* property an expense belongs to, not the requester's role, so
    the destroy action additionally requires IsSuperAdmin.
    """

    serializer_class = ExpenseSerializer
    permission_classes = [IsAuthenticated, ScopedToOwnProperty]
    filterset_fields = ["property", "category", "method", "tenant"]
    search_fields = ["description", "vendor"]
    ordering_fields = ["date", "amount", "created_at"]

    def get_permissions(self):
        if self.action == "destroy":
            return [IsAuthenticated(), IsSuperAdmin()]
        return super().get_permissions()

    @action(
        detail=False,
        methods=["get"],
        url_path="pending-advance-returns",
        permission_classes=[IsAuthenticated, IsSuperAdmin],
        filter_backends=[],
        pagination_class=None,
    )
    def pending_advance_returns(self, request):
        """Tenants (active or checked out) with an advance refund still
        pending - see `pending_advance_returns()` below. Registered as a
        router action so it is routed *before* the `<pk>` detail route,
        which would otherwise swallow this URL and answer "Not found."."""
        return Response(pending_advance_returns(request))

    def get_queryset(self):
        qs = Expense.objects.select_related("property", "category", "tenant")
        user = self.request.user
        if not user.is_super_admin:
            qs = qs.filter(Q(property_id=user.property_id) | Q(category__splits_across_properties=True))
        return qs


class ExpenseSummaryView(APIView):
    """
    GET /api/v1/expenses/summary/?property=<uuid>

    The stat-card figures on the frontend's Expenses page: total
    operational spend, total advance returns, combined total outflow, and
    a per-category breakdown (source data for its pie chart). Super_admin
    may pass `?property=<uuid>` to scope to any one property; staff are
    always scoped to their own property regardless of that param, each
    including their share of any company-wide "Common Expense" entries -
    see expense_breakdown().
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        if request.user.is_super_admin:
            property_id = request.query_params.get("property")
        else:
            property_id = request.user.property_id
        # Pending bank expenses are not in the accounts until approved.
        expenses_qs = Expense.objects.approved().select_related("category")
        return Response(expense_breakdown(expenses_qs, property_id=property_id))


def pending_advance_returns(request):
    """
    Every tenant - active OR checked out - whose deposit refund is still
    pending, worked out from the money actually recorded, never from the
    tenant record's stated `advance_amount`:

        pending = advance cash received  (PaymentTransactions on the
                                          tenant's ADVANCE payments)
                - advance already refunded (Advance Return expenses
                                          linked to that tenant)

    Tenants whose refund is already paid in full (pending <= 0), or who never
    paid an advance, are left out. Amounts are whole dirhams (round_money),
    the same rule the UI displays. Checked-out tenants are listed first,
    since theirs is the refund that is actually due.
    """
    from apps.receivables.models import Payment, PaymentTransaction

    tenants = Tenant.objects.select_related("room", "room__property")
    property_id = request.query_params.get("property")
    if property_id:
        tenants = tenants.filter(room__property_id=property_id)

    received_by_tenant = {
        row["payment__tenant_id"]: row["total"]
        for row in PaymentTransaction.objects.approved().filter(
            payment__type=Payment.Type.ADVANCE, payment__tenant__in=tenants
        )
        .values("payment__tenant_id")
        .annotate(total=Sum("amount"))
    }
    returned_by_tenant = {
        row["tenant_id"]: row["total"]
        for row in Expense.objects.filter(category__is_advance_return=True, tenant__in=tenants)
        .values("tenant_id")
        .annotate(total=Sum("amount"))
    }

    rows = []
    for tenant in tenants:
        received = round_money(received_by_tenant.get(tenant.id, 0))
        if received <= 0:
            continue
        returned = round_money(returned_by_tenant.get(tenant.id, 0))
        pending = received - returned
        if pending <= 0:
            continue  # refund already paid in full
        rows.append(
            {
                "tenant_id": str(tenant.id),
                "name": tenant.full_name,
                "status": tenant.status,
                "property_id": str(tenant.room.property_id),
                "property_name": tenant.room.property.name,
                "room_id": str(tenant.room_id),
                "room_number": tenant.room.number,
                "received": received,
                "returned": returned,
                "pending": pending,
            }
        )

    rows.sort(key=lambda r: (r["status"] != Tenant.Status.CHECKED_OUT, r["name"].lower()))
    return rows


class PendingAdvanceReturnsView(APIView):
    """
    GET /api/v1/expenses/pending-advance-returns/?property=<uuid>

    Same data as the `pending-advance-returns` action on ExpenseViewSet
    (which is what actually serves the URL, so no urls.py change is
    needed); kept so an explicit `path()` to it, if present, still works.
    Advance data is admin-only in this app, so super_admin only.
    """

    permission_classes = [IsAuthenticated, IsSuperAdmin]

    def get(self, request):
        return Response(pending_advance_returns(request))