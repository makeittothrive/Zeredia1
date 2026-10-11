"""
Aggregation logic backing apps.reports' two endpoints:

- build_range_report(): the whole Reports.jsx page for a given
  from/to window, optionally scoped to one property.
- build_monthly_summary(): the month-over-month revenue-vs-expenses
  trend used by Dashboard.jsx's line chart (and referenced as the
  "connect this endpoint" placeholder on Reports.jsx itself).

Every calculation here is a direct, faithful port of the equivalent
helper in the frontend's utils/helpers.js (propExpenseShare,
incomeInRange, expensesInRange, monthlyReceivable) so the numbers the
API returns match what the frontend already computes client-side from
raw data - this is what lets Reports.jsx be simplified to call the API
instead of re-deriving everything itself.
"""
import datetime
from decimal import Decimal

from django.db.models import Q, Sum

from apps.expenses.models import Expense
from apps.expenses.models import PaymentMethod as ExpensePaymentMethod
from apps.properties.models import Property
from apps.receivables.models import CustomIncome, Payment, PaymentMethod, PaymentTransaction
from apps.rooms.models import Room
from apps.rooms.services import room_status_counts

ZERO = Decimal("0.00")


def _month_bounds(month_start):
    """Given the 1st of a month, returns the 1st of the following month (exclusive upper bound)."""
    if month_start.month == 12:
        return month_start.replace(year=month_start.year + 1, month=1)
    return month_start.replace(month=month_start.month + 1)


def _expense_share_for_property(expenses, property_id, active_property_count):
    """
    Mirrors the frontend's `propExpenseShare`/`expensesInRange`: a
    property's attributable expense total from a given list of Expense
    objects is its own direct entries plus an equal share of every
    company-wide ("splits_across_properties") entry in that same list.

    `expenses` is a plain Python list (not a queryset) because callers
    already fetch it once and reuse it across several properties/months
    - re-querying per property/month would multiply the DB round trips
    for no benefit.
    """
    direct = sum((e.amount for e in expenses if e.property_id == property_id), ZERO)
    common_total = sum((e.amount for e in expenses if e.category.splits_across_properties), ZERO)
    if not active_property_count:
        return direct + common_total
    return direct + (common_total / active_property_count)


def _expense_share_for_property_by_method(expenses, property_id, active_property_count, method):
    """
    Same idea as `_expense_share_for_property`, restricted to one payment
    `method` (cash/bank) - used for the Cash/Bank Received cash-flow
    figures, which need to net against a property's *share* of a
    company-wide expense the same way the Expenses/Net figures already
    do, instead of silently dropping common ("splits_across_properties")
    expenses entirely because they carry no single property_id.
    """
    direct = sum((e.amount for e in expenses if e.property_id == property_id and e.method == method), ZERO)
    common_total = sum(
        (e.amount for e in expenses if e.category.splits_across_properties and e.method == method), ZERO
    )
    if not active_property_count:
        return direct + common_total
    return direct + (common_total / active_property_count)


def _income_in_range(transactions, date_from, date_to):
    """
    Mirrors `incomeInRange`: cash/bank/total *rent* collected within
    [date_from, date_to]. `transactions` must already be rent-only -
    advance/deposit collections are never income (see user guide s2) so
    callers filter those out before reaching here.
    """
    in_range = [t for t in transactions if date_from <= t.date <= date_to]
    cash = sum((t.amount for t in in_range if t.method == PaymentMethod.CASH), ZERO)
    bank = sum((t.amount for t in in_range if t.method == PaymentMethod.BANK), ZERO)
    return {"cash": cash, "bank": bank, "total": cash + bank}


def _custom_income_in_range(custom_income, date_from, date_to):
    """Same shape as `_income_in_range`, for CustomIncome entries (cash/bank/total)."""
    in_range = [ci for ci in custom_income if date_from <= ci.date <= date_to]
    cash = sum((ci.amount for ci in in_range if ci.method == PaymentMethod.CASH), ZERO)
    bank = sum((ci.amount for ci in in_range if ci.method == PaymentMethod.BANK), ZERO)
    return {"cash": cash, "bank": bank, "total": cash + bank}


def _scope_properties(user, requested_property):
    """
    Resolves which properties a request is scoped to.

    `requested_property` is already permission-checked by the calling
    serializer (staff can never end up with someone else's property
    here) - this just applies it: super_admin with no explicit property
    sees the whole portfolio, everyone else sees exactly one property
    (or none, if a staff user has none assigned).
    """
    if user.is_super_admin:
        if requested_property is not None:
            return [requested_property]
        return list(Property.objects.all())

    return [requested_property] if requested_property is not None else []


def _empty_range_report(is_super_admin, date_from, date_to):
    """Returned when a staff user has no property assigned - mirrors the frontend's zeroed-out state."""
    return {
        "is_super_admin": is_super_admin,
        "range": {"from": date_from, "to": date_to},
        "overview": {
            "occupancy": {
                "total_rooms": 0,
                "occupied": 0,
                "vacant": 0,
                "maintenance": 0,
                "occupancy_rate": 0.0,
            },
            "net_income": ZERO,
            "advance_held": ZERO,
            "advance_returns": ZERO,
        },
        "period": {
            "cash_received": ZERO,
            "bank_received": ZERO,
            "total_income": ZERO,
            "expenses": ZERO,
            "net": ZERO,
            "receivables_due": {"total": ZERO, "collected": ZERO, "balance": ZERO},
        },
        "by_property": [],
        "net_income_by_property": [],
    }


def build_range_report(*, user, date_from, date_to, property_=None):
    """
    Builds the full payload for GET /api/v1/reports/range/.

    `property_` is a resolved Property instance or None - callers pass
    the already-validated value from ReportRangeQuerySerializer, which
    has already enforced that a staff user can only ever be scoped to
    their own property.
    """
    is_super_admin = user.is_super_admin
    my_properties = _scope_properties(user, property_)

    if not my_properties:
        return _empty_range_report(is_super_admin, date_from, date_to)

    my_property_ids = [p.id for p in my_properties]
    active_property_count = Property.objects.filter(is_active=True).count()

    # --- Occupancy (reuses the same helper the dashboard/properties app already relies on) ---
    rooms_qs = Room.objects.filter(property_id__in=my_property_ids)
    occupancy = room_status_counts(rooms_qs)

    # --- Base querysets for this scope ---
    payments_qs = Payment.objects.filter(tenant__room__property_id__in=my_property_ids).select_related(
        "tenant", "tenant__room"
    )
    transactions = list(
        PaymentTransaction.objects.approved().filter(payment__in=payments_qs).select_related(
            "payment", "payment__tenant", "payment__tenant__room"
        )
    )
    # `payment__tenant__room__property_id` is annotated per-transaction below via the parent
    # payment, so property-level slicing of `transactions` doesn't need another query.
    for t in transactions:
        t.property_id = t.payment.tenant.room.property_id

    # Income is rent collected only - advance/deposit collections are money
    # held for the tenant, not earnings (user guide s2). Custom income is
    # real earnings and belongs on the income side alongside rent.
    rent_transactions = [t for t in transactions if t.payment.type == Payment.Type.RENT]

    custom_income_qs = CustomIncome.objects.approved().filter(property_id__in=my_property_ids).select_related("property")
    # Company-wide custom income (property=None) is only counted on the
    # unfiltered, whole-portfolio view - a single-property drill-down
    # shouldn't absorb income that isn't attributable to that property.
    if property_ is None and is_super_admin:
        custom_income_qs = CustomIncome.objects.approved().filter(
            Q(property_id__in=my_property_ids) | Q(property__isnull=True)
        ).select_related("property")
    custom_income = list(custom_income_qs)

    all_expenses = list(Expense.objects.approved().select_related("category").all())
    non_advance_return = [e for e in all_expenses if not e.category.is_advance_return]
    advance_return = [e for e in all_expenses if e.category.is_advance_return]
    # Unfiltered - every expense in range, advance returns included. Used
    # only for Cash-Flow-style figures (cash/bank movement, "Cash Flow by
    # Property"), where a refunded deposit is correctly a real outflow.
    in_range_expenses = [e for e in all_expenses if date_from <= e.date <= date_to]
    # Operating costs only, in range. Used for the Profit & Loss figures
    # ("Total Expenses" / "Net Income") - a refunded deposit is cash out,
    # not a business cost, so it must never reduce reported profit
    # (user guide s2/s4/s13).
    in_range_operational_expenses = [e for e in non_advance_return if date_from <= e.date <= date_to]

    # --- Overview figures (mirrors Reports.jsx's top stat cards) ---
    # `overview.net_income` used to be computed all-time here, while the
    # "Net" figure in the Date Range Filter panel below (`period.net`) was
    # already correctly scoped to [date_from, date_to] - two Net Income
    # numbers on the same page that disagreed with each other and ignored
    # the date picker (user guide s13: "the whole page recalculates for
    # that window"). `overview.net_income` is computed together with
    # `period.net` further down instead, from the same in-range figures,
    # so the two never diverge again.
    advance_returns_total = sum((e.amount for e in advance_return if e.property_id in my_property_ids), ZERO)

    # Advance Held = actual advance cash collected (PaymentTransactions
    # against ADVANCE-type Payments), minus advance already refunded -
    # not a tenant's stated `advance_amount` field, and not filtered by
    # tenant status. Using real transactions (like rent's `_income_in_range`
    # already does) means a checked-out tenant whose deposit hasn't been
    # refunded yet still counts as held, instead of silently dropping out
    # the moment they check out (see user guide s2/s4).
    advance_received = (
        PaymentTransaction.objects.approved().filter(
            payment__type=Payment.Type.ADVANCE,
            payment__tenant__room__property_id__in=my_property_ids,
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )
    advance_held = advance_received

    # --- Date-range figures (mirrors the "Date Range Filter" panel) ---
    rent_income_range = _income_in_range(rent_transactions, date_from, date_to)
    custom_income_range = _custom_income_in_range(custom_income, date_from, date_to)
    # Advance (security deposit) money actually received in the range is shown
    # in the same Cash / Bank / Total cards as rent, and advance returns in
    # Expenses - the panel reflects real money in and out.
    advance_transactions = [t for t in transactions if t.payment.type == Payment.Type.ADVANCE]
    advance_in_range = _income_in_range(advance_transactions, date_from, date_to)
    advance_return_in_range = [e for e in advance_return if date_from <= e.date <= date_to]

    def _returned(pid):
        return sum((e.amount for e in advance_return_in_range if e.property_id == pid), ZERO)

    def _returned_by_method(pid, method):
        """Deposits refunded in the range for one property, paid by `method` (cash/bank)."""
        return sum(
            (e.amount for e in advance_return_in_range if e.property_id == pid and e.method == method), ZERO
        )

    # Cash / Bank Received are net of EVERY expense paid by that same method
    # (operating costs, broker commission, advance returns, and each property's
    # share of company-wide expenses): an expense paid in cash comes out of Cash
    # Received, one paid by bank out of Bank Received. (Total Income is left
    # gross; the expenses show under Expenses.) Only approved expenses are
    # counted - pending bank expenses are not in the accounts yet.

    income_range = {
        "cash": rent_income_range["cash"] + custom_income_range["cash"] + advance_in_range["cash"],
        "bank": rent_income_range["bank"] + custom_income_range["bank"] + advance_in_range["bank"],
        "total": rent_income_range["total"] + custom_income_range["total"] + advance_in_range["total"],
    }
    # Earnings only (no deposits) - feeds the top "Net Income" card, which is
    # defined as Revenue - Operating Expenses.
    earnings_total = rent_income_range["total"] + custom_income_range["total"]
    # Profit & Loss "Total Expenses" / "Net Income" for the range - operating
    # costs only (see in_range_operational_expenses comment above).
    operational_expense_total = sum(
        (
            _expense_share_for_property(in_range_operational_expenses, pid, active_property_count)
            for pid in my_property_ids
        ),
        ZERO,
    )
    # Expenses card = operating costs + deposits refunded in the range.
    period_expense_total = operational_expense_total + sum((_returned(pid) for pid in my_property_ids), ZERO)
    # Cash Flow figures still net against every outflow, including advance
    # returns - a refund really did leave the cash drawer/bank this period -
    # and including each property's share of a company-wide ("Common
    # Expense") entry, the same way `_expense_share_for_property` already
    # does for the Expenses/Net figures above. A plain `property_id in
    # my_property_ids` filter would silently skip common expenses entirely
    # (they carry property_id=None), understating cash/bank outflow by the
    # full amount of any shared expense paid in cash or bank.
    cash_expenses = sum(
        (
            _expense_share_for_property_by_method(
                in_range_expenses, pid, active_property_count, ExpensePaymentMethod.CASH
            )
            for pid in my_property_ids
        ),
        ZERO,
    )
    bank_expenses = sum(
        (
            _expense_share_for_property_by_method(
                in_range_expenses, pid, active_property_count, ExpensePaymentMethod.BANK
            )
            for pid in my_property_ids
        ),
        ZERO,
    )

    period_payments = list(
        payments_qs.filter(due_date__gte=date_from, due_date__lte=date_to).prefetch_related("transactions", "bad_debts")
    )
    # Net of approved bad debt (written off) - it is neither collected nor still owed.
    receivables_total = sum((p.amount - p.written_off_amount for p in period_payments), ZERO)
    receivables_collected = sum((p.approved_collected_amount for p in period_payments), ZERO)

    # --- Per-property breakdown table (super_admin sees every row; staff sees their single row) ---
    by_property = []
    net_income_by_property = []
    for p in my_properties:
        p_rent_transactions = [t for t in rent_transactions if t.property_id == p.id]
        p_custom_income = [ci for ci in custom_income if ci.property_id == p.id]
        p_rent_income_range = _income_in_range(p_rent_transactions, date_from, date_to)
        p_custom_income_range = _custom_income_in_range(p_custom_income, date_from, date_to)
        p_advance_in_range = _income_in_range(
            [t for t in advance_transactions if t.property_id == p.id], date_from, date_to
        )
        p_income_range = {
            "cash": p_rent_income_range["cash"] + p_custom_income_range["cash"] + p_advance_in_range["cash"],
            "bank": p_rent_income_range["bank"] + p_custom_income_range["bank"] + p_advance_in_range["bank"],
            "total": p_rent_income_range["total"] + p_custom_income_range["total"] + p_advance_in_range["total"],
        }
        # Operational expenses only, matching `period_expense_total` above -
        # a refunded deposit must not reduce a property's reported Net
        # any more than it reduces the portfolio-level Net Income.
        p_period_expense = _expense_share_for_property(
            in_range_operational_expenses, p.id, active_property_count
        ) + _returned(p.id)
        by_property.append(
            {
                "property_id": p.id,
                "property_name": p.name,
                "cash": p_income_range["cash"]
                - _expense_share_for_property_by_method(
                    in_range_expenses, p.id, active_property_count, ExpensePaymentMethod.CASH
                ),
                "bank": p_income_range["bank"]
                - _expense_share_for_property_by_method(
                    in_range_expenses, p.id, active_property_count, ExpensePaymentMethod.BANK
                ),
                "income": p_income_range["total"],
                "expenses": p_period_expense,
                "net": p_income_range["total"] - p_period_expense,
            }
        )

        p_rent_collected_all_time = sum((t.amount for t in p_rent_transactions), ZERO)
        p_custom_income_all_time = sum((ci.amount for ci in p_custom_income), ZERO)
        p_collected_all_time = p_rent_collected_all_time + p_custom_income_all_time
        p_operational_expense = _expense_share_for_property(non_advance_return, p.id, active_property_count)
        net_income_by_property.append(
            {
                "property_id": p.id,
                "property_name": p.name,
                "income": p_collected_all_time - p_operational_expense,
            }
        )

    return {
        "is_super_admin": is_super_admin,
        "range": {"from": date_from, "to": date_to},
        "overview": {
            "occupancy": occupancy,
            # Same figure as `period.net` below (Total Income − operating
            # Total Expenses, for the selected date range) - see comment
            # above where the old all-time calculation used to live.
            "net_income": earnings_total - operational_expense_total,
            "advance_held": advance_held,
            "advance_returns": advance_returns_total,
        },
        "period": {
            "cash_received": income_range["cash"] - cash_expenses,
            "bank_received": income_range["bank"] - bank_expenses,
            "total_income": income_range["total"],
            "expenses": period_expense_total,
            "net": income_range["total"] - period_expense_total,
            "receivables_due": {
                "total": receivables_total,
                "collected": receivables_collected,
                "balance": receivables_total - receivables_collected,
            },
        },
        "by_property": by_property,
        "net_income_by_property": net_income_by_property,
    }


def build_monthly_summary(*, user, months, property_=None):
    """
    Builds the payload for GET /api/v1/reports/summary/: `months` trailing
    calendar months (oldest first, current month last) of collected
    revenue vs. attributable expenses for the requesting user's scope.
    """
    my_properties = _scope_properties(user, property_)
    if not my_properties:
        return {"monthly": []}

    my_property_ids = [p.id for p in my_properties]
    active_property_count = Property.objects.filter(is_active=True).count()

    today = datetime.date.today()
    month_starts = []
    year, month = today.year, today.month
    for offset in range(months - 1, -1, -1):
        m = month - offset
        y = year
        while m <= 0:
            m += 12
            y -= 1
        month_starts.append(datetime.date(y, m, 1))

    earliest = month_starts[0]

    # Revenue here is rent collected only - advance/deposit collections
    # aren't earnings - plus custom income (user guide s2).
    rent_transactions = list(
        PaymentTransaction.objects.approved().filter(
            payment__tenant__room__property_id__in=my_property_ids,
            payment__type=Payment.Type.RENT,
            date__gte=earliest,
        ).select_related("payment")
    )
    custom_income_qs = CustomIncome.objects.approved().filter(property_id__in=my_property_ids, date__gte=earliest)
    if property_ is None and user.is_super_admin:
        custom_income_qs = CustomIncome.objects.approved().filter(
            (Q(property_id__in=my_property_ids) | Q(property__isnull=True)) & Q(date__gte=earliest)
        )
    custom_income = list(custom_income_qs)
    expenses = list(
        Expense.objects.approved().select_related("category").filter(date__gte=earliest)
    )

    monthly = []
    for month_start in month_starts:
        month_end_exclusive = _month_bounds(month_start)
        month_rent_transactions = [t for t in rent_transactions if month_start <= t.date < month_end_exclusive]
        month_custom_income = [ci for ci in custom_income if month_start <= ci.date < month_end_exclusive]
        month_expenses = [e for e in expenses if month_start <= e.date < month_end_exclusive]

        revenue = sum((t.amount for t in month_rent_transactions), ZERO) + sum(
            (ci.amount for ci in month_custom_income), ZERO
        )
        expense_total = sum(
            (_expense_share_for_property(month_expenses, pid, active_property_count) for pid in my_property_ids),
            ZERO,
        )

        monthly.append(
            {
                "month": month_start.strftime("%Y-%m"),
                "m": month_start.strftime("%b"),
                "rev": revenue,
                "exp": expense_total,
            }
        )

    return {"monthly": monthly}