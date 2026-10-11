import datetime
from decimal import Decimal

from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.money import round_money
from apps.properties.models import Property
from apps.rooms.models import Room
from apps.rooms.services import room_status_counts
from apps.tenants.models import Tenant
from apps.tenants.serializers import TenantSerializer, TenantStaffSerializer


class DashboardSummaryView(APIView):
    """
    GET /api/v1/dashboard/summary/

    Occupancy is always included, scoped to the requesting user's role.
    `financials` (net revenue, overdue, advance held, this month's
    receivables) is only populated for super_admin - staff get it omitted
    entirely (not zeroed out) so the frontend's "Restricted" pill has
    nothing to accidentally leak. Staff still get an `overdue_count` for
    their own property, matching the small overdue-invoice-count widget
    on their dashboard.

    `financials.gross_revenue` (and `net_revenue`) is rent collected plus
    custom income - advance/deposit collections are excluded, since a
    deposit is money held for the tenant, not earnings - minus operating
    expenses only. Advance Return entries are reported separately
    (`expenses.advance_returns`) and are NOT subtracted from `net_revenue`:
    refunding a deposit reduces cash, not profit (user guide s2/s4) - see
    `_financials()`.

    The Dashboard is documented as a live snapshot of the *current
    calendar month*, not a running total (user guide s4) - so
    `gross_revenue`/`income`/`expenses`/`net_revenue` are all scoped to
    the current month only. `overdue`/`advance_held` stay all-time
    snapshots, per how the guide defines those two specifically - see
    `_financials()`.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        rooms_qs = Room.objects.select_related("property", "property__group")
        properties_qs = Property.objects.select_related("group")
        tenants_qs = Tenant.objects.select_related("room", "room__property")

        if not user.is_super_admin:
            if not user.property_id:
                return Response(self._empty_payload())
            rooms_qs = rooms_qs.filter(property_id=user.property_id)
            properties_qs = properties_qs.filter(id=user.property_id)
            tenants_qs = tenants_qs.filter(room__property_id=user.property_id)

        # Same catch-up as PaymentViewSet.get_queryset(): open-ended
        # (no check-out date) active tenancies are billed in arrears up
        # through "today", and there's no cron job in this project to
        # advance that billing as real time passes - re-syncing here too
        # means the "This Month's Receivables" figures are correct even
        # if this is the very first endpoint hit this session (before
        # Receivables has ever been loaded).
        from apps.tenants.billing import sync_rent_schedule

        for tenant in tenants_qs.filter(status=Tenant.Status.ACTIVE, check_out__isnull=True):
            sync_rent_schedule(tenant)

        occupancy = room_status_counts(rooms_qs)

        by_property = [
            {
                "property_id": str(prop.id),
                "property_name": prop.name,
                **room_status_counts(rooms_qs.filter(property_id=prop.id)),
            }
            for prop in properties_qs
        ]

        by_group = []
        if user.is_super_admin:
            group_ids = properties_qs.values_list("group_id", flat=True).distinct()
            for group_id in group_ids:
                group_rooms = rooms_qs.filter(property__group_id=group_id)
                group_name = (
                    properties_qs.filter(group_id=group_id).first().group.name
                    if group_id
                    else "Ungrouped"
                )
                by_group.append({"group": group_name, **room_status_counts(group_rooms)})

        active_tenant_count = tenants_qs.filter(status=Tenant.Status.ACTIVE).count()

        payload = {
            "generated_at": timezone.now(),
            "role": user.role,
            "occupancy": occupancy,
            "by_property": by_property,
            "by_group": by_group,
            "active_tenant_count": active_tenant_count,
            "checking_out_soon": self._checking_out_soon(tenants_qs, user, within_days=15, limit=7),
        }

        # Local import: apps.dashboard sits above tenants/receivables, so
        # importing Payment here (rather than at module load) keeps this
        # view resilient if receivables is ever removed/disabled.
        from apps.receivables.models import Payment

        payments_qs = Payment.objects.select_related("tenant", "tenant__room").prefetch_related("transactions", "bad_debts")
        if not user.is_super_admin:
            payments_qs = payments_qs.filter(tenant__room__property_id=user.property_id)
            payload["overdue_count"] = sum(1 for p in payments_qs if p.computed_status == "overdue")
        else:
            # Local import for the same reason as Payment above - keeps
            # this view resilient if apps.expenses is ever disabled.
            from apps.expenses.models import Expense
            from apps.receivables.models import CustomIncome

            expenses_qs = Expense.objects.approved().select_related("category")
            custom_income_qs = CustomIncome.objects.approved()
            payload["financials"] = self._financials(payments_qs, expenses_qs, custom_income_qs)

        return Response(payload)

    @staticmethod
    def _checking_out_soon(tenants_qs, user, within_days, limit):
        today = datetime.date.today()
        horizon = today + datetime.timedelta(days=within_days)
        qs = tenants_qs.filter(
            status=Tenant.Status.ACTIVE, check_out__gte=today, check_out__lte=horizon
        ).order_by("check_out")[:limit]
        serializer_cls = TenantSerializer if user.is_super_admin else TenantStaffSerializer
        return serializer_cls(qs, many=True).data

    @staticmethod
    def _financials(payments_qs, expenses_qs, custom_income_qs):
        today = datetime.date.today()
        month_start = today.replace(day=1)
        if today.month == 12:
            next_month_start = today.replace(year=today.year + 1, month=1, day=1)
        else:
            next_month_start = today.replace(month=today.month + 1, day=1)

        payments = list(payments_qs)

        # `gross_revenue`/`income`/`expenses`/`net_revenue` back the
        # Dashboard's "Net Income (This Month)" card (user guide s4),
        # which is documented as a live snapshot of the *current
        # calendar month only* - not a running total. So, unlike
        # `overdue_amount`/`advance_held` below (deliberately all-time
        # snapshots - see their own comments), every figure that feeds
        # `net_revenue` here is scoped to [month_start, next_month_start).
        #
        # Rent income is scoped by when it was actually *collected*
        # (PaymentTransaction.date), not the invoice's due_date - a
        # payment due in an earlier month but collected this month
        # counts as this month's income, matching how cash actually
        # arrived. `p.transactions.all()` rides the caller's
        # `payments_qs.prefetch_related("transactions")` rather than
        # re-querying per payment.
        rent_collected = sum(
            t.amount
            for p in payments
            if p.type == "rent"
            for t in p.transactions.all()
            if t.is_approved and month_start <= t.date < next_month_start
        )
        custom_income_total = sum(
            ci.amount for ci in custom_income_qs if month_start <= ci.date < next_month_start
        )
        gross_collected = rent_collected + custom_income_total

        # Overdue and Advance Held are point-in-time snapshots, not
        # scoped to the current month - the guide defines them as "every
        # invoice whose due date has passed" and "all ACTIVE tenants"
        # respectively (s4), with no month restriction, so these still
        # look across every payment.
        overdue_payments = [p for p in payments if p.computed_status == "overdue"]
        overdue_amount = sum(p.balance for p in overdue_payments)

        # Rent-only, matching the "This Month's Receivables (Rent)" card
        # title and the frontend's per-property breakdown below it.
        # Advance/deposit invoices are tracked separately (Advance Held).
        this_month = [
            p for p in payments if p.type == "rent" and month_start <= p.due_date < next_month_start
        ]

        # Built per property first, then summed for the portfolio row, so the
        # "By Property" card can never disagree with the overall card: the
        # overall figures ARE the sum of the property rows. Amounts are
        # rounded to whole dirhams per property (the same rule the UI uses
        # to display them, see common.money.round_money) BEFORE subtracting,
        # so Total - Collected = Outstanding holds exactly on screen instead
        # of drifting by 1 from independently-rounded decimals
        # (e.g. 1756.6 -> 1,757, 1635.4 -> 1,635, but 1756.6 - 1635.4 = 121).
        # `p.transactions.all()` rides the prefetch; `p.collected_amount`
        # would re-query per payment.
        by_property_raw = {}
        for p in this_month:
            row = by_property_raw.setdefault(
                str(p.tenant.room.property_id),
                {"total": Decimal("0"), "collected": Decimal("0"), "unpaid_count": 0},
            )
            # Only approved money counts; pending bank payments wait for reconciliation.
            paid = sum((t.amount for t in p.transactions.all() if t.is_approved), Decimal("0"))
            # Approved bad debt is written off: it shrinks what is still owed (so Total - Collected
            # = Outstanding keeps holding) but is never counted as collected.
            written_off = p.written_off_amount
            row["total"] += p.amount - written_off
            row["collected"] += paid
            if round_money(p.amount - written_off - paid) > 0:
                row["unpaid_count"] += 1

        this_month_by_property = []
        for property_id, row in by_property_raw.items():
            total = round_money(row["total"])
            collected = round_money(row["collected"])
            this_month_by_property.append(
                {
                    "property_id": property_id,
                    "total": total,
                    "collected": collected,
                    "balance": total - collected,
                    "unpaid_count": row["unpaid_count"],
                }
            )
        this_month_total = sum((r["total"] for r in this_month_by_property), Decimal("0"))
        this_month_collected = sum((r["collected"] for r in this_month_by_property), Decimal("0"))
        this_month_unpaid_count = sum(r["unpaid_count"] for r in this_month_by_property)

        expenses = list(expenses_qs)

        # Advance Held = deposit cash actually received (PaymentTransactions
        # on ADVANCE payments) minus deposits already refunded (all-time
        # Advance Return expenses). Not the tenant's stated advance_amount,
        # not the invoice's due amount, and not filtered by tenant status -
        # so a checked-out tenant whose deposit hasn't been refunded yet
        # still counts as held. Same basis as the Reports page.
        advance_received = sum(
            t.amount for p in payments if p.type == "advance" for t in p.transactions.all() if t.is_approved
        )
        advance_returned_total = sum(e.amount for e in expenses if e.category.is_advance_return)
        advance_held = advance_received - advance_returned_total

        # Bad Debt = APPROVED write-offs only (all-time). Pending and rejected
        # entries are ignored. It is not income and not an expense - just money
        # that was owed and will never be collected.
        approved_bad_debts = [
            b for p in payments for b in p.bad_debts.all() if b.status == "approved"
        ]
        bad_debt_total = sum((b.amount for b in approved_bad_debts), Decimal("0"))
        bad_debt_count = len({b.payment_id for b in approved_bad_debts})

        # Advance summary (all-time, same basis as Advance Held): deposit
        # cash received, deposits refunded, and the net still held - both
        # portfolio-wide and per property. Received is attributed to the
        # property of the tenant's room; returns to Expense.property
        # (Advance Return categories are never company-wide, see
        # Expense.clean()). Whole-dirham rounding before subtracting so
        # Advance - Return = Net always holds on screen.
        adv_by_property_raw = {}
        for p in payments:
            if p.type != "advance":
                continue
            row = adv_by_property_raw.setdefault(
                str(p.tenant.room.property_id), {"advance": Decimal("0"), "returned": Decimal("0")}
            )
            row["advance"] += sum((t.amount for t in p.transactions.all() if t.is_approved), Decimal("0"))
        for e in expenses:
            if not e.category.is_advance_return or e.property_id is None:
                continue
            row = adv_by_property_raw.setdefault(
                str(e.property_id), {"advance": Decimal("0"), "returned": Decimal("0")}
            )
            row["returned"] += e.amount

        advance_by_property = []
        for property_id, row in adv_by_property_raw.items():
            adv = round_money(row["advance"])
            ret = round_money(row["returned"])
            advance_by_property.append(
                {"property_id": property_id, "advance": adv, "advance_return": ret, "net": adv - ret}
            )
        advance_total = sum((r["advance"] for r in advance_by_property), Decimal("0"))
        advance_return_total = sum((r["advance_return"] for r in advance_by_property), Decimal("0"))
        # Also scoped to the current month, dated by Expense.date, so
        # `net_revenue` never mixes a this-month income figure with an
        # all-time expense figure.
        month_expenses = [e for e in expenses if month_start <= e.date < next_month_start]
        operational_expenses = sum(e.amount for e in month_expenses if not e.category.is_advance_return)
        advance_returns = sum(e.amount for e in month_expenses if e.category.is_advance_return)
        total_expenses = operational_expenses + advance_returns

        return {
            "gross_revenue": gross_collected,
            "income": {
                "rent_collected": rent_collected,
                "custom_income": custom_income_total,
                "total": gross_collected,
            },
            "expenses": {
                "operational": operational_expenses,
                "advance_returns": advance_returns,
                "total": total_expenses,
            },
            # Net Income (profit) is Income minus OPERATING costs only.
            # Advance/deposit returns are a cash outflow, not a business
            # cost - refunding a deposit is never a loss (user guide s2/s4)
            # - so `total_expenses` (which includes advance_returns, and is
            # still reported above for the Cash-Flow-style "total outflow"
            # figure) must never be subtracted from profit.
            "net_revenue": gross_collected - operational_expenses,
            "overdue": {"amount": overdue_amount, "count": len(overdue_payments)},
            "advance_held": advance_held,
            "bad_debt": {"amount": bad_debt_total, "count": bad_debt_count},
            "advance_summary": {
                "advance": advance_total,
                "advance_return": advance_return_total,
                "net": advance_total - advance_return_total,
                "by_property": advance_by_property,
            },
            "this_month_receivables": {
                "total": this_month_total,
                "collected": this_month_collected,
                "balance": this_month_total - this_month_collected,
                "unpaid_count": this_month_unpaid_count,
                "by_property": this_month_by_property,
            },
        }

    @staticmethod
    def _empty_payload():
        empty_occupancy = {
            "total_rooms": 0,
            "occupied": 0,
            "vacant": 0,
            "maintenance": 0,
            "occupancy_rate": 0.0,
        }
        return {
            "generated_at": timezone.now(),
            "occupancy": empty_occupancy,
            "by_property": [],
            "by_group": [],
            "active_tenant_count": 0,
            "checking_out_soon": [],
            "overdue_count": 0,
        }