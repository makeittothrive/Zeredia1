"""
Financial figures for one Property, powering the "Net Income" and
"- AED x returned" note on the Properties page cards (user guide s5):

    Net Income (per property, Admin) - the same profit formula, limited to
    that property. If any advances were returned, a small - AED x returned
    note appears beneath it (a cash note; it does not reduce profit).

All-time, like the rest of the Properties page (there's no date-range
picker here, unlike Reports) - not scoped to any window.
"""
from decimal import Decimal

from django.db.models import Sum

ZERO = Decimal("0.00")


def property_net_income(property_):
    """
    Returns (net_income, advance_returned) for `property_`:

    - net_income = (rent collected + custom income) - (operating expenses +
      broker commission), for this property only. Advance/deposit
      collections are excluded entirely - a deposit is money held for the
      tenant, not earnings (user guide s2) - and a company-wide "Common
      Expense" entry contributes this property's equal share (the real
      active-property count, not a hardcoded number - see
      apps.expenses.models.Expense.get_per_property_share()).
    - advance_returned = total Advance Return expenses booked against this
      property. This is a cash-flow note only and is never subtracted from
      net_income (refunding a deposit is never a loss - user guide s2/s4).
    """
    # Local imports: apps.properties sits below apps.expenses/receivables in
    # the dependency graph, so these avoid a circular import at module load.
    from apps.expenses.models import Expense
    from apps.properties.models import Property
    from apps.receivables.models import Payment, PaymentTransaction

    rent_collected = (
        PaymentTransaction.objects.approved().filter(
            payment__type=Payment.Type.RENT,
            payment__tenant__room__property_id=property_.id,
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )

    custom_income = (
        property_.custom_income_entries.approved().aggregate(total=Sum("amount"))["total"] or ZERO
    )

    direct_expenses = (
        Expense.objects.approved().filter(
            property_id=property_.id, category__is_advance_return=False
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )
    common_expenses = (
        Expense.objects.approved().filter(
            category__splits_across_properties=True, category__is_advance_return=False
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )
    active_property_count = Property.objects.filter(is_active=True).count()
    common_share = (common_expenses / active_property_count) if active_property_count else common_expenses
    operational_expenses = direct_expenses + common_share

    advance_returned = (
        Expense.objects.approved().filter(
            property_id=property_.id, category__is_advance_return=True
        ).aggregate(total=Sum("amount"))["total"]
        or ZERO
    )

    net_income = rent_collected + custom_income - operational_expenses
    return net_income, advance_returned