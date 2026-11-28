import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Q, Sum
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.approval import approval_fields_for
from apps.common.pagination import LargePageNumberPagination
from apps.common.permissions import IsSuperAdmin, IsSuperAdminOrReadOnly, ScopedToOwnProperty

from .models import BadDebt, CustomIncome, CustomIncomeCategory, Payment, PaymentTransaction
from .serializers import (
    CustomIncomeCategorySerializer,
    CustomIncomeSerializer,
    PaymentSerializer,
    PaymentWriteSerializer,
)


def _parse_amount(raw, field_name="amount"):
    try:
        amount = Decimal(str(raw))
    except (InvalidOperation, TypeError):
        raise ValidationError({field_name: "Must be a valid decimal number."})
    if amount <= 0:
        raise ValidationError({field_name: "Must be greater than zero."})
    return amount


METHODS = ("cash", "bank", "bad_debt")


def _record_bad_debt(payment, amount, date, note, user):
    """
    Records a BAD DEBT against `payment` (caller holds the row lock). Nothing is
    collected and the balance does not drop yet - an admin must approve it on
    the Bad Debt page first. Amounts already awaiting approval are reserved, so
    the same balance can't be written off twice.
    """
    if payment.type != Payment.Type.RENT:
        raise ValidationError({"method": "Bad debt can only be recorded against rent payments."})
    available = payment.balance - payment.pending_bad_debt_amount
    if amount > available:
        raise ValidationError(
            {"amount": f"Exceeds the remaining balance of {available} (amounts already awaiting bad-debt approval are excluded)."}
        )
    return BadDebt.objects.create(
        payment=payment,
        amount=amount,
        date=date,
        note=(note or "").strip()[:255],
        recorded_by=user if getattr(user, "is_authenticated", False) else None,
    )


class PaymentViewSet(viewsets.ModelViewSet):
    """
    Rent + advance receivables. Super_admin sees every property; staff
    are scoped to their own assigned property (both at the list level,
    via get_queryset(), and at the object level for direct-id access,
    via ScopedToOwnProperty).

    `status` query param filters by the *computed* status (paid / partial
    / pending / overdue) even though it isn't a stored column.
    """

    pagination_class = LargePageNumberPagination
    permission_classes = [IsAuthenticated, ScopedToOwnProperty]
    filterset_fields = ["tenant", "tenant__room", "tenant__room__property", "type"]
    search_fields = ["tenant__full_name", "period_label"]
    ordering_fields = ["due_date", "amount", "created_at"]

    # sync_rent_schedule() (called from get_queryset(), below) deletes every
    # currently-unpaid RENT payment for an open-ended tenant and recreates
    # the schedule from scratch - so any payment id fetched *before* a sync
    # runs is no longer valid *after* it runs. That's harmless for actions
    # that return a fresh list (the caller only ever sees the new ids), but
    # it's destructive for anything that looks up one specific id someone
    # already has in hand (record-payment, destroy, retrieve, record-by-
    # room): the very row being acted on can be deleted-and-recreated by
    # the sync a split second before the lookup runs, so the id the caller
    # sent 404s ("No Payment matches the given query") even though it was
    # valid when they fetched it moments earlier. Only the bulk/browse
    # actions below are safe to sync on.
    SYNCING_ACTIONS = {"list", "outstanding_by_room"}

    def get_permissions(self):
        # Create/record-payment/list/retrieve are open to both roles
        # (staff record rent collected at their own property); delete is
        # Admin-only (user guide s10/s15: "Delete (trash icon - Admin
        # only)") - ScopedToOwnProperty alone only checks *whose* property
        # a payment belongs to, not the requester's role, so destroy
        # additionally requires IsSuperAdmin. Mirrors ExpenseViewSet.
        if self.action == "destroy":
            return [IsAuthenticated(), IsSuperAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        # Open-ended (no check-out date) active tenancies are billed
        # up through "today" (monthly rent up front, weekly/daily in arrears) (see billing.sync_rent_schedule) -
        # there's no cron/scheduled job in this project to advance that
        # billing as real time passes, so instead it's kept caught up
        # here, on every receivables *list* read: re-sync any active
        # tenant (scoped the same way the rest of this queryset is) who
        # has no check-out date yet, picking up any billing cycle that
        # has fully elapsed since the last time this ran. Already-paid
        # periods are always left untouched by sync_rent_schedule, so
        # this is safe to repeat on every list request.
        #
        # This must NOT run for actions that look a payment up by id
        # (record-payment, destroy, retrieve, record-by-room) - see
        # SYNCING_ACTIONS above - or the sync can delete-and-recreate the
        # very row the caller is about to act on, out from under it.
        #
        # An optional `?bill_through=YYYY-MM-DD` on the list read lets the
        # caller look (and collect) further ahead than today - e.g. the
        # Receivables page's "to" date filter, so an admin filtering up to
        # a future date sees every full calendar month due by then and can
        # record payment against those months in advance, even though the
        # tenancy has no check-out date yet. It can only extend the
        # horizon, never shrink it below the real today - a past or
        # invalid value is just ignored, so this never hides a period
        # that has genuinely already come due.
        # Only the first page of a list read syncs. The client walks every page
        # in a row; re-syncing between pages was slow (once per page) and
        # delete-and-recreated unpaid invoices mid-walk, so rows could shift
        # between pages and be listed twice or skipped.
        page_param = self.request.query_params.get("page")
        is_follow_up_page = self.action == "list" and page_param not in (None, "", "1")
        if self.action in self.SYNCING_ACTIONS and not is_follow_up_page:
            from apps.tenants.billing import sync_rent_schedule
            from apps.tenants.models import Tenant

            today = datetime.date.today()
            horizon = today
            bill_through_param = self.request.query_params.get("bill_through")
            if bill_through_param:
                try:
                    requested = datetime.date.fromisoformat(bill_through_param)
                except ValueError:
                    requested = None
                if requested and requested > horizon:
                    horizon = requested

            open_ended_tenants = Tenant.objects.filter(
                status=Tenant.Status.ACTIVE, check_out__isnull=True
            ).filter(
                # Skip tenants already synced through this horizon (see Tenant.rent_synced_through).
                Q(rent_synced_through__isnull=True) | Q(rent_synced_through__lt=horizon)
            ).select_related("room")
            if not self.request.user.is_super_admin:
                open_ended_tenants = open_ended_tenants.filter(room__property_id=self.request.user.property_id)
            for tenant in open_ended_tenants:
                sync_rent_schedule(tenant, today=horizon)

        qs = Payment.objects.select_related(
            "tenant", "tenant__room", "tenant__room__property"
        ).prefetch_related("transactions", "bad_debts")
        if not self.request.user.is_super_admin:
            qs = qs.filter(tenant__room__property_id=self.request.user.property_id)
        status_param = self.request.query_params.get("status")
        if status_param:
            matching_ids = [p.id for p in qs if p.computed_status == status_param]
            qs = qs.filter(id__in=matching_ids)
        return qs

    def get_serializer_class(self):
        if self.action in ("list", "retrieve"):
            return PaymentSerializer
        return PaymentWriteSerializer

    def destroy(self, request, *args, **kwargs):
        """A rent/advance invoice that already has money recorded against it
        can't be deleted - its PaymentTransaction rows would cascade away
        and the collection history would be lost. Reverse the payment(s)
        first. (PaymentTransaction.payment is CASCADE, not PROTECT, since a
        fully-unpaid invoice should still delete cleanly - so this has to
        be enforced here rather than by the DB.)"""
        payment = self.get_object()
        if payment.bad_debts.exclude(status=BadDebt.Status.REJECTED).exists():
            raise ValidationError(
                {"detail": "Cannot delete this receivable - it has a bad-debt entry recorded against it."}
            )
        if payment.transactions.exists():
            raise ValidationError(
                {
                    "detail": (
                        "Cannot delete this receivable - it already has payment(s) recorded "
                        "against it. Reverse the payment(s) first."
                    )
                }
            )
        return super().destroy(request, *args, **kwargs)

    @action(detail=True, methods=["post"], url_path="record-payment")
    def record_payment(self, request, pk=None):
        """Records a single collection (full or partial) against this payment."""
        amount = _parse_amount(request.data.get("amount"))
        method = request.data.get("method")
        date = request.data.get("date")
        if method not in METHODS:
            raise ValidationError({"method": "Must be 'cash', 'bank' or 'bad_debt'."})
        if not date:
            raise ValidationError({"date": "This field is required."})

        # get_object() runs the normal get_queryset() + permission checks
        # first, so an unauthorized/cross-property request is rejected
        # before we ever take a row lock.
        payment = self.get_object()

        with transaction.atomic():
            payment = Payment.objects.select_for_update().get(pk=payment.pk)
            balance = payment.balance
            if method == "bad_debt":
                _record_bad_debt(payment, amount, date, request.data.get("note"), request.user)
            else:
                if amount > balance:
                    raise ValidationError({"amount": f"Exceeds the remaining balance of {balance}."})
                PaymentTransaction.objects.create(
                    payment=payment,
                    amount=amount,
                    method=method,
                    date=date,
                    **approval_fields_for(method, request.data.get("transaction_number", "")),
                )

        payment.refresh_from_db()
        return Response(PaymentSerializer(payment, context=self.get_serializer_context()).data)

    @action(detail=False, methods=["get"], url_path="outstanding-by-room")
    def outstanding_by_room(self, request):
        """All not-yet-fully-paid receivables for every tenant currently tied to a room."""
        room_id = request.query_params.get("room")
        if not room_id:
            raise ValidationError({"room": "This query parameter is required."})
        qs = self.get_queryset().filter(tenant__room_id=room_id)
        outstanding = [p for p in qs if p.computed_status != "paid"]
        return Response(PaymentSerializer(outstanding, many=True, context=self.get_serializer_context()).data)

    @action(detail=False, methods=["post"], url_path="record-by-room")
    def record_by_room(self, request):
        """
        Bulk-records collections for several outstanding payments in one
        room at once (same date/method for all) - powers the frontend's
        "Record by Room" modal.

        Body: {"room": "<uuid>", "method": "cash", "date": "2026-05-25",
               "entries": [{"payment": "<uuid>", "amount": 500}, ...]}

        The whole batch is one transaction: if any entry is invalid or
        would overdraw its payment, nothing in the batch is recorded.
        """
        room_id = request.data.get("room")
        method = request.data.get("method")
        date = request.data.get("date")
        entries = request.data.get("entries") or []

        if not room_id:
            raise ValidationError({"room": "This field is required."})
        if method not in METHODS:
            raise ValidationError({"method": "Must be 'cash', 'bank' or 'bad_debt'."})
        if not date:
            raise ValidationError({"date": "This field is required."})
        if not entries:
            raise ValidationError({"entries": "At least one entry is required."})

        updated_payments = []
        with transaction.atomic():
            for entry in entries:
                payment_id = entry.get("payment")
                if not payment_id:
                    raise ValidationError({"entries": "Each entry needs a 'payment' id."})
                try:
                    # self.get_queryset() (not Payment.objects) so staff can't
                    # reach a payment outside their own property this way either.
                    payment = self.get_queryset().select_for_update().get(id=payment_id, tenant__room_id=room_id)
                except Payment.DoesNotExist:
                    raise ValidationError({"entries": f"Payment {payment_id} does not belong to room {room_id}."})

                amount = _parse_amount(entry.get("amount"), field_name="entries.amount")
                balance = payment.balance
                if method == "bad_debt":
                    _record_bad_debt(payment, amount, date, request.data.get("note"), request.user)
                    updated_payments.append(payment)
                    continue
                if amount > balance:
                    raise ValidationError(
                        {"entries": f"Amount for payment {payment_id} exceeds its remaining balance of {balance}."}
                    )
                PaymentTransaction.objects.create(
                    payment=payment,
                    amount=amount,
                    method=method,
                    date=date,
                    **approval_fields_for(method, request.data.get("transaction_number", "")),
                )
                updated_payments.append(payment)

        for p in updated_payments:
            p.refresh_from_db()
        serializer = PaymentSerializer(updated_payments, many=True, context=self.get_serializer_context())
        return Response(serializer.data)


class CustomIncomeCategoryViewSet(viewsets.ModelViewSet):
    """Custom-income categories (e.g. 'Parking Fee') are a shared lookup
    list, not property-scoped data - staff can read them (needed to fill
    the category dropdown when logging their own property's income) but
    only super_admin can add/rename/delete one."""

    queryset = CustomIncomeCategory.objects.all()
    serializer_class = CustomIncomeCategorySerializer
    permission_classes = [IsAuthenticated, IsSuperAdminOrReadOnly]
    search_fields = ["name"]


class CustomIncomeViewSet(viewsets.ModelViewSet):
    """One-off income entries not tied to a tenancy. Super_admin sees every
    property; staff are scoped to their own property's entries plus any
    company-wide (property=None) ones."""

    serializer_class = CustomIncomeSerializer
    permission_classes = [IsAuthenticated, ScopedToOwnProperty]
    filterset_fields = ["property", "category", "method"]
    ordering_fields = ["date", "amount", "created_at"]

    def get_permissions(self):
        # Same reasoning as PaymentViewSet above: delete is Admin-only
        # per the user guide, even though create/list are open to staff.
        if self.action == "destroy":
            return [IsAuthenticated(), IsSuperAdmin()]
        return super().get_permissions()

    def get_queryset(self):
        qs = CustomIncome.objects.select_related("property", "category").all()
        user = self.request.user
        if not user.is_super_admin:
            qs = qs.filter(Q(property_id=user.property_id) | Q(property__isnull=True))
        return qs


class ReceivablesSummaryView(APIView):
    """
    GET /api/v1/receivables/summary/

    The stat-card figures on the frontend's Receivables page: total
    collected (rent + advance + custom income), pending balance, overdue
    (amount + count), and custom income total (+ count). Super_admin sees
    every property's figures; staff see only their own property's (plus
    company-wide custom income).
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        payments = Payment.objects.prefetch_related("transactions", "bad_debts").all()
        custom_income = CustomIncome.objects.approved()
        if not request.user.is_super_admin:
            payments = payments.filter(tenant__room__property_id=request.user.property_id)
            custom_income = custom_income.filter(
                Q(property_id=request.user.property_id) | Q(property__isnull=True)
            )

        # Accounts only count APPROVED money; pending bank entries wait for reconciliation.
        total_collected = sum(p.approved_collected_amount for p in payments)
        # Pending bank payments don't reduce what is owed until an admin approves them.
        total_pending_balance = sum(p.approved_balance for p in payments if p.approved_balance > 0)
        overdue_payments = [p for p in payments if p.computed_status == "overdue"]
        total_overdue = sum(p.balance for p in overdue_payments)

        custom_income_total = custom_income.aggregate(total=Sum("amount"))["total"] or 0
        custom_income_count = custom_income.count()

        # Optional ?from=YYYY-MM-DD&to=YYYY-MM-DD: money actually RECEIVED in that
        # window (by payment date, not by the invoice's due date) - the same
        # basis as the Reports page's Total Income. Approved money only:
        # rent + advance collections plus approved custom income.
        def _parse_day(name):
            raw = request.query_params.get(name)
            try:
                return datetime.date.fromisoformat(raw) if raw else None
            except ValueError:
                return None

        date_from, date_to = _parse_day("from"), _parse_day("to")
        total_collected_in_range = None
        if date_from or date_to:
            range_tx = PaymentTransaction.objects.approved().filter(payment__in=payments)
            range_ci = custom_income
            if date_from:
                range_tx = range_tx.filter(date__gte=date_from)
                range_ci = range_ci.filter(date__gte=date_from)
            if date_to:
                range_tx = range_tx.filter(date__lte=date_to)
                range_ci = range_ci.filter(date__lte=date_to)
            total_collected_in_range = (range_tx.aggregate(total=Sum("amount"))["total"] or 0) + (
                range_ci.aggregate(total=Sum("amount"))["total"] or 0
            )

        return Response(
            {
                "total_collected": total_collected + custom_income_total,
                "total_collected_in_range": total_collected_in_range,
                "pending_balance": total_pending_balance,
                "overdue": {"amount": total_overdue, "count": len(overdue_payments)},
                "custom_income": {"total": custom_income_total, "count": custom_income_count},
            }
        )