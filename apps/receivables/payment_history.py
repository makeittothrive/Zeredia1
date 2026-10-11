"""
Support code for the frontend's "Payment History" page.

The page shows one line per *customer* (TenantProfile - the real-world
person, matched across stays by phone number, see tenants.models) who has
at least one rent/advance invoice with approved money collected (fully or
partially paid) matching the current filters.
Clicking a row opens a modal with the customer's complete ledger: every
rent/advance invoice (paid or not, across every one of their tenancies)
plus every "Advance Return" (deposit refund) recorded against them.
Broker commission is deliberately never included here - it isn't money
paid by or owed to the customer.

There is no dedicated model for "a customer's payment history" - it's
assembled on read from Payment (+ its PaymentTransaction rows) and, for
the ledger, Expense rows flagged is_advance_return. A TenantProfile can
be missing on old data (see TenantProfile - profile is only guaranteed
from TenantWriteSerializer.create() onward), so every lookup here falls
back to grouping by the single Tenant row when profile_id is None.
"""
import datetime
from decimal import Decimal

from django.db.models import Q
from django.shortcuts import get_object_or_404
from rest_framework import serializers, viewsets
from rest_framework.exceptions import NotFound
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.common.approval import ApprovalStatus
from apps.common.money import round_money
from apps.expenses.models import Expense
from apps.tenants.models import Tenant, TenantProfile

from .models import Payment, PaymentTransaction

TENANT_KEY_PREFIX = "tenant-"


# ---------------------------------------------------------------- helpers


def _approved_txs(payment):
    """Transactions that count in the accounts. Pending bank payments (not yet
    approved on the Reconciliation page) are left out. Filters in Python so it
    rides the prefetched `.all()` instead of running a query per invoice."""
    return [t for t in payment.transactions.all() if t.approval_status == ApprovalStatus.APPROVED]


def _collected(payment):
    # Approved money only - see _approved_txs.
    return sum((t.amount for t in _approved_txs(payment)), Decimal("0"))


def _payment_status(payment):
    """Mirrors Payment.computed_status but reads the prefetched transactions."""
    collected = _collected(payment)
    if round_money(payment.amount - collected - payment.written_off_amount) <= 0:
        return "paid"
    if collected > 0:
        return "partial"
    return "overdue" if payment.due_date < datetime.date.today() else "pending"


def _row_key(tenant):
    return str(tenant.profile_id) if tenant.profile_id else f"{TENANT_KEY_PREFIX}{tenant.id}"


class PaymentHistoryPagination(PageNumberPagination):
    page_size = 20
    page_size_query_param = "page_size"
    max_page_size = 100

    def get_paginated_response(self, data):
        return Response(
            {
                "count": self.page.paginator.count,
                "page": self.page.number,
                "page_size": self.get_page_size(self.request),
                "total_pages": self.page.paginator.num_pages,
                "results": data,
            }
        )


# ------------------------------------------------------------- list rows


def _scoped_payment_queryset(user):
    qs = Payment.objects.select_related(
        "tenant", "tenant__profile", "tenant__room", "tenant__room__property"
    ).prefetch_related("transactions", "bad_debts")
    if not user.is_super_admin:
        qs = qs.filter(tenant__room__property_id=user.property_id) if user.property_id else qs.none()
    return qs


def build_customer_rows(request):
    """
    One row per customer with at least one PAID or PARTIALLY paid invoice matching the
    current filters (?q, ?property, ?type, ?method, ?due_from, ?due_to) -
    totals on the row only reflect the matching invoices, same rule the
    Receivables page uses for its own filtered totals.
    """
    user = request.user
    params = request.query_params
    qs = _scoped_payment_queryset(user)

    type_param = params.get("type")
    if type_param in (Payment.Type.RENT, Payment.Type.ADVANCE):
        qs = qs.filter(type=type_param)

    property_param = params.get("property")
    if property_param:
        qs = qs.filter(tenant__room__property_id=property_param)

    due_from = params.get("due_from")
    due_to = params.get("due_to")
    if due_from:
        qs = qs.filter(due_date__gte=due_from)
    if due_to:
        qs = qs.filter(due_date__lte=due_to)

    q = (params.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(tenant__full_name__icontains=q) | Q(tenant__profile__full_name__icontains=q))

    method_param = params.get("method")
    if method_param in ("cash", "bank"):
        # A join through transactions can fan a Payment out to several rows
        # (one per matching transaction) - distinct() collapses that back
        # down to one Payment per row before we ever start grouping.
        qs = qs.filter(transactions__method=method_param).distinct()

    groups = {}
    order = []
    for payment in qs:
        # Any invoice with approved money against it counts - fully paid OR
        # partially paid. Invoices with nothing collected are skipped.
        status = _payment_status(payment)
        if status not in ("paid", "partial"):
            continue

        tenant = payment.tenant
        key = _row_key(tenant)
        if key not in groups:
            groups[key] = {
                "id": key,
                "profile_id": str(tenant.profile_id) if tenant.profile_id else None,
                "name": tenant.profile.full_name if tenant.profile_id else tenant.full_name,
                "phone": tenant.profile.phone if tenant.profile_id else tenant.phone,
                "properties": set(),
                "invoice_count": 0,
                "total_paid": Decimal("0"),
                "cash_total": Decimal("0"),
                "bank_total": Decimal("0"),
                "last_payment_date": None,
            }
            order.append(key)

        g = groups[key]
        g["properties"].add(tenant.room.property.name)
        g["invoice_count"] += 1
        # Fully paid -> the invoice amount; partial -> only what was actually collected.
        g["total_paid"] += payment.amount if status == "paid" else _collected(payment)
        for tx in _approved_txs(payment):
            if tx.method == "cash":
                g["cash_total"] += tx.amount
            elif tx.method == "bank":
                g["bank_total"] += tx.amount
            if g["last_payment_date"] is None or tx.date > g["last_payment_date"]:
                g["last_payment_date"] = tx.date

    rows = []
    for key in order:
        g = groups[key]
        g["properties"] = sorted(g["properties"])
        rows.append(g)

    rows.sort(key=lambda r: r["last_payment_date"] or datetime.date.min, reverse=True)
    return rows


class CustomerRowSerializer(serializers.Serializer):
    id = serializers.CharField()
    profile_id = serializers.CharField(allow_null=True)
    name = serializers.CharField()
    phone = serializers.CharField()
    properties = serializers.ListField(child=serializers.CharField())
    invoice_count = serializers.IntegerField()
    total_paid = serializers.DecimalField(max_digits=12, decimal_places=2)
    cash_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    bank_total = serializers.DecimalField(max_digits=12, decimal_places=2)
    last_payment_date = serializers.DateField(allow_null=True)


# ------------------------------------------------------------ detail ledger


class PaymentHistoryTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentTransaction
        fields = ["id", "amount", "method", "date", "approval_status"]
        read_only_fields = fields


class PaymentHistoryPaymentSerializer(serializers.ModelSerializer):
    """One invoice line (rent or advance) in the customer's ledger - paid
    or not, so the modal shows the full picture, not just settled ones."""

    transactions = PaymentHistoryTransactionSerializer(many=True, read_only=True)
    collected_amount = serializers.SerializerMethodField()
    balance = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()
    property_name = serializers.CharField(source="tenant.room.property.name", read_only=True)
    room_number = serializers.CharField(source="tenant.room.number", read_only=True)

    class Meta:
        model = Payment
        fields = [
            "id",
            "type",
            "period_label",
            "amount",
            "due_date",
            "collected_amount",
            "balance",
            "status",
            "transactions",
            "property_name",
            "room_number",
        ]
        read_only_fields = fields

    def get_collected_amount(self, obj):
        return _collected(obj)

    def get_balance(self, obj):
        return round_money(obj.amount - _collected(obj) - obj.written_off_amount)

    def get_status(self, obj):
        return _payment_status(obj)


class AdvanceReturnSerializer(serializers.ModelSerializer):
    """An 'Advance Return' (deposit refund) Expense entry linked to one of
    this customer's tenancies. Never includes Broker Commission entries -
    those are a different ExpenseCategory entirely and aren't queried here."""

    property_name = serializers.SerializerMethodField()
    category_name = serializers.CharField(source="category.name", read_only=True)

    class Meta:
        model = Expense
        fields = ["id", "amount", "method", "date", "description", "vendor", "property_name", "category_name"]
        read_only_fields = fields

    def get_property_name(self, obj):
        return obj.property.name if obj.property_id else None


def _tenants_for_key(request, key):
    """Resolves the row `id` (a TenantProfile uuid, or "tenant-<uuid>" for
    the profile-less fallback) back to the set of Tenant rows it covers,
    scoped to the requesting user's own property when they're staff."""
    user = request.user
    if key.startswith(TENANT_KEY_PREFIX):
        tenants = Tenant.objects.filter(pk=key[len(TENANT_KEY_PREFIX):])
        profile = None
    else:
        profile = get_object_or_404(TenantProfile, pk=key)
        tenants = Tenant.objects.filter(profile=profile)

    tenants = tenants.select_related("room", "room__property")
    if not user.is_super_admin:
        tenants = tenants.filter(room__property_id=user.property_id) if user.property_id else tenants.none()

    if not tenants.exists():
        raise NotFound("No payment history found for this customer.")
    return profile, list(tenants)


def build_customer_detail(request, key):
    profile, tenants = _tenants_for_key(request, key)
    tenant_ids = [t.id for t in tenants]
    anchor = tenants[0]

    payments = (
        Payment.objects.filter(tenant_id__in=tenant_ids)
        .select_related("tenant", "tenant__room", "tenant__room__property")
        .prefetch_related("transactions", "bad_debts")
        .order_by("-due_date", "-created_at")
    )
    advance_returns = (
        Expense.objects.filter(tenant_id__in=tenant_ids, category__is_advance_return=True)
        .select_related("property", "category")
        .order_by("-date")
    )

    total_billed = sum((p.amount for p in payments), Decimal("0"))
    total_collected = sum((_collected(p) for p in payments), Decimal("0"))
    total_advance_returned = sum((e.amount for e in advance_returns), Decimal("0"))

    return {
        "id": str(profile.id) if profile else _row_key(anchor),
        "profile_id": str(profile.id) if profile else None,
        "name": profile.full_name if profile else anchor.full_name,
        "phone": profile.phone if profile else anchor.phone,
        "email": profile.email if profile else anchor.email,
        "is_blacklisted": profile.is_blacklisted if profile else False,
        "blacklisted_reason": profile.blacklisted_reason if profile else "",
        "tenancies": [
            {
                "id": t.id,
                "property_name": t.room.property.name,
                "room_number": t.room.number,
                "check_in": t.check_in,
                "check_out": t.check_out,
                "status": t.status,
            }
            for t in tenants
        ],
        "payments": PaymentHistoryPaymentSerializer(payments, many=True).data,
        "advance_returns": AdvanceReturnSerializer(advance_returns, many=True).data,
        "totals": {
            "total_billed": total_billed,
            "total_collected": total_collected,
            "total_advance_returned": total_advance_returned,
        },
    }


# ------------------------------------------------------------------ view


class PaymentHistoryViewSet(viewsets.ViewSet):
    """
    GET /api/v1/receivables/payment-history/            -> paginated customer rows
    GET /api/v1/receivables/payment-history/<id>/        -> one customer's full ledger

    `<id>` is either a TenantProfile uuid or "tenant-<Tenant uuid>" for the
    (rare) profile-less fallback - always the `id` a list row already came
    back with, so the frontend never has to know which case it is.
    """

    permission_classes = [IsAuthenticated]

    def list(self, request):
        rows = build_customer_rows(request)
        paginator = PaymentHistoryPagination()
        page = paginator.paginate_queryset(rows, request, view=self)
        serializer = CustomerRowSerializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    def retrieve(self, request, pk=None):
        data = build_customer_detail(request, pk)
        return Response(data)
