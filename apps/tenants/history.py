"""
Support code for the frontend's "History" page: every *past* tenancy
(status=checked_out), newest departure first.

Each Tenant row is one tenancy. A person who checked out and later booked
again has one checked-out row (shown here) and one active/pending row
(not shown here - it's their current stay, so it lives on Tenants /
Bookings). That is what gives "previous stays only" without any extra
bookkeeping.
"""
import datetime
from decimal import Decimal

import django_filters
from django.db.models import DateField, Q
from django.db.models.functions import Coalesce, TruncDate
from rest_framework import serializers
from rest_framework.pagination import PageNumberPagination
from rest_framework.response import Response

from apps.brokers.models import BrokerSettings
from apps.common.money import round_money
from apps.receivables.models import Payment, PaymentTransaction

from apps.common.rbac import can_see_tenant_financials
from .models import Tenant
from .serializers import TenantSerializer, TenantStaffSerializer


def left_on_expression():
    """
    The date a tenant left. `check_out` is optional and the check-out
    action only flips the status (it doesn't stamp a date), so a tenant
    who was checked out without a check-out date ever being entered falls
    back to the day their record was marked checked out.
    """
    return Coalesce("check_out", TruncDate("updated_at"), output_field=DateField())


# ---------------------------------------------------------------- filters


class TenantHistoryFilter(django_filters.FilterSet):
    """
    ?q=            name / phone / email / broker / room number
                   (+ ID number, super_admin only)
    ?property=     property id
    ?room_type=    room type id
    ?check_in_from / ?check_in_to      inclusive, YYYY-MM-DD
    ?check_out_from / ?check_out_to    inclusive, YYYY-MM-DD (uses `left_on`)
    """

    q = django_filters.CharFilter(method="filter_q")
    property = django_filters.UUIDFilter(field_name="room__property_id")
    room_type = django_filters.UUIDFilter(field_name="room__room_type_id")
    check_in_from = django_filters.DateFilter(field_name="check_in", lookup_expr="gte")
    check_in_to = django_filters.DateFilter(field_name="check_in", lookup_expr="lte")
    check_out_from = django_filters.DateFilter(field_name="left_on", lookup_expr="gte")
    check_out_to = django_filters.DateFilter(field_name="left_on", lookup_expr="lte")

    class Meta:
        model = Tenant
        fields = []

    def filter_q(self, queryset, name, value):
        value = (value or "").strip()
        if not value:
            return queryset
        cond = (
            Q(full_name__icontains=value)
            | Q(phone__icontains=value)
            | Q(email__icontains=value)
            | Q(broker__name__icontains=value)
            | Q(room__number__icontains=value)
        )
        # ID numbers are hidden from staff everywhere else, so staff can't
        # search by them either (that would leak whether a number exists).
        if self.request is not None and can_see_tenant_financials(self.request.user):
            cond |= Q(id_number__icontains=value)
        return queryset.filter(cond)


class HistoryPagination(PageNumberPagination):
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


# ------------------------------------------------------ list / detail rows


class TenantHistorySerializer(TenantSerializer):
    """Full (super_admin) representation + `left_on`."""

    left_on = serializers.DateField(read_only=True)

    class Meta(TenantSerializer.Meta):
        fields = TenantSerializer.Meta.fields + ["left_on"]
        read_only_fields = fields


class TenantHistoryStaffSerializer(TenantStaffSerializer):
    """Staff-restricted representation + `left_on`."""

    left_on = serializers.DateField(read_only=True)

    class Meta(TenantStaffSerializer.Meta):
        fields = TenantStaffSerializer.Meta.fields + ["left_on"]
        read_only_fields = fields


# --------------------------------------------- detail-only financial blocks


class HistoryTransactionSerializer(serializers.ModelSerializer):
    class Meta:
        model = PaymentTransaction
        fields = ["id", "amount", "method", "date", "approval_status"]
        read_only_fields = fields


def _collected(payment):
    # Reads .all() (not Payment.collected_amount, which re-queries) so it
    # rides the `payments__transactions` prefetch - same approach as
    # BaseTenantSerializer.get_outstanding().
    # Approved money only: pending bank payments don't count until an admin
    # approves them on the Reconciliation page.
    return sum(
        (t.amount for t in payment.transactions.all() if t.approval_status == "approved"),
        Decimal("0"),
    )


class HistoryPaymentSerializer(serializers.ModelSerializer):
    """
    One invoice line with its collections. The paid/partial/pending/overdue
    rule mirrors Payment.computed_status; it's re-stated here only so it can
    use the prefetched transactions instead of one query per invoice.
    """

    transactions = HistoryTransactionSerializer(many=True, read_only=True)
    collected_amount = serializers.SerializerMethodField()
    balance = serializers.SerializerMethodField()
    status = serializers.SerializerMethodField()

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
        ]
        read_only_fields = fields

    def get_collected_amount(self, obj):
        return _collected(obj)

    def get_balance(self, obj):
        return round_money(obj.amount - _collected(obj) - obj.written_off_amount)

    def get_status(self, obj):
        collected = _collected(obj)
        if round_money(obj.amount - collected - obj.written_off_amount) <= 0:
            return "paid"
        if collected > 0:
            return "partial"
        return "overdue" if obj.due_date < datetime.date.today() else "pending"


def _broker_block(tenant):
    """Same formula as brokers.services.brokers_summary: one-off first month rent * rate,
    with the rate resolved per BrokerSettings.rate_for_tenant() (outside vs staff
    broker, and stay length for staff brokers)."""
    if not tenant.broker_name or tenant.status not in (Tenant.Status.ACTIVE, Tenant.Status.CHECKED_OUT):
        return None
    rate = BrokerSettings.rate_for_tenant(tenant)
    commission = (tenant.commission_base_rent * rate).quantize(Decimal("0.01"))
    payouts = list(tenant.broker_payments.all())
    paid = sum((bp.amount for bp in payouts), Decimal("0"))
    return {
        "broker_name": tenant.broker_name,
        "rate": rate,
        "commission": commission,
        "paid": paid,
        "balance": max(commission - paid, Decimal("0")),
        "payments": [
            {"id": bp.id, "amount": bp.amount, "date": bp.date, "method": bp.method} for bp in payouts
        ],
    }


def history_financial_extras(tenant):
    """super_admin-only extras for the History detail modal."""
    payments = sorted(tenant.payments.all(), key=lambda p: (p.due_date, p.created_at))
    total_billed = sum((p.amount for p in payments), Decimal("0"))
    total_collected = sum((_collected(p) for p in payments), Decimal("0"))
    return {
        "payments": HistoryPaymentSerializer(payments, many=True).data,
        "financials": {"total_billed": total_billed, "total_collected": total_collected},
        "broker_commission": _broker_block(tenant),
    }