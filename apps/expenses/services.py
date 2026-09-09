from apps.properties.models import Property


def expense_breakdown(expenses_qs, property_id=None):
    """
    Given an Expense queryset, returns the same shape the frontend's
    Expenses page computes locally (total operational, advance returns,
    total outflow, per-category breakdown) - but computed server-side so
    it isn't re-derived (and potentially drift) client-side, and so the
    "Common Expense" split uses the real active-property count instead of
    a hardcoded number.

    If `property_id` is given, scopes to that property's own expenses
    PLUS every company-wide (splits_across_properties) expense, with the
    company-wide amount divided by the active-property count - mirroring
    the frontend's `fp!=="all"` filtering + "(1/8 share)" display logic.
    Otherwise (company-wide view) every expense counts at its full amount.
    """
    expenses = list(expenses_qs.select_related("category"))

    active_property_count = Property.objects.filter(is_active=True).count()

    if property_id:
        expenses = [
            e for e in expenses if str(e.property_id) == str(property_id) or e.category.splits_across_properties
        ]

    def effective_amount(expense):
        if property_id and expense.category.splits_across_properties:
            return expense.get_per_property_share(active_property_count)
        return expense.amount

    operational = [e for e in expenses if not e.category.is_advance_return]
    advance_returns = [e for e in expenses if e.category.is_advance_return]

    total_operational = sum(effective_amount(e) for e in operational)
    total_advance_returns = sum(effective_amount(e) for e in advance_returns)

    by_category = {}
    for e in expenses:
        by_category[e.category.name] = by_category.get(e.category.name, 0) + effective_amount(e)

    return {
        "total_operational": total_operational,
        "advance_returns": total_advance_returns,
        "total_outflow": total_operational + total_advance_returns,
        "by_category": [{"category": name, "amount": amount} for name, amount in by_category.items()],
    }
