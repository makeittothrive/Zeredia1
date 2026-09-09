from django.db.models import Q
from rest_framework import viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.permissions import IsSuperAdmin, IsSuperAdminOrReadOnly, ScopedToOwnProperty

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
        expenses_qs = Expense.objects.select_related("category")
        return Response(expense_breakdown(expenses_qs, property_id=property_id))
