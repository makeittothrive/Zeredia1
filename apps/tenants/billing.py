"""
The automated rent-billing engine described in the User Guide, section 8
("How rent is scheduled").

Rent is billed on a cycle that matches the room's `rent_term`
(daily / weekly / monthly), in arrears:

- monthly: each period runs from the check-in day-of-month to the same
  day the next month, due on that day. Month-end dates are handled
  sensibly (clamped to the last day of a shorter month, then back to
  the original day once it exists again - e.g. a check-in on the 31st
  bills on 28/29 Feb, then back to the 31st in March).
- weekly: each period runs from check-in to check-in + 7 days, due on
  that day, repeating every 7 days.
- daily: each period runs from check-in to check-in + 1 day, due on
  that day, repeating every day.

If a stay ends part-way through a cycle, the final period is prorated
by that cycle's actual length and is due on the check-out date.

A per-tenant discount schedule (TenantDiscountPeriod) drives billing
regardless of term: each rent period is charged the discounted rate
for the calendar month it *starts* in, if that month falls in a
discount window, otherwise the full agreed_rent.

This module is pure - it has no knowledge of the ORM's Payment model, so
it can be unit tested without a database. `sync_rent_schedule` (bottom of
file) is the only function that touches the database.
"""

import calendar
import datetime
from dataclasses import dataclass
from decimal import Decimal

from apps.common.money import round_money

DAILY = "daily"
WEEKLY = "weekly"
MONTHLY = "monthly"


def add_months(d, months):
    """
    Adds `months` calendar months to date `d`, clamping the day to the
    last day of the resulting month if it doesn't have that many days.
    Always computed from `d`'s original day - never chained - so a
    clamp in one month (e.g. Feb) does not "stick" for later months
    (e.g. back to the 31st in March).
    """
    total = d.month - 1 + months
    year = d.year + total // 12
    month = total % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return datetime.date(year, month, day)


def _cycle_start(check_in, n, rent_term):
    """
    Returns the start date of the n-th billing cycle (0-indexed) for the
    given term. Monthly steps by calendar months (via add_months);
    weekly/daily step by a fixed number of days, so they never drift
    around month-end the way calendar-month math would.
    """
    if rent_term == DAILY:
        return check_in + datetime.timedelta(days=n)
    if rent_term == WEEKLY:
        return check_in + datetime.timedelta(weeks=n)
    return add_months(check_in, n)


def _label_for(period_start, period_end, rent_term):
    if rent_term == MONTHLY:
        return period_start.strftime("%B %Y")
    return f"{period_start:%d %b %Y} - {period_end:%d %b %Y}"


@dataclass(frozen=True)
class RentPeriod:
    period_start: datetime.date
    period_end: datetime.date
    due_date: datetime.date
    amount: Decimal
    label: str
    discounted: bool
    prorated: bool


def _month_key(d):
    return datetime.date(d.year, d.month, 1)


def _rate_for_period(period_start, agreed_rent, discount_periods):
    """
    discount_periods: iterable of objects/dicts with from_month, to_month
    (both the 1st of a calendar month) and discounted_rent. The period
    is discounted if the calendar month it *starts* in falls within any
    window. This is independent of rent_term - a daily or weekly rent
    period is still checked against the calendar month it starts in.
    """
    month = _month_key(period_start)
    for dp in discount_periods:
        from_month = getattr(dp, "from_month", None) or dp["from_month"]
        to_month = getattr(dp, "to_month", None) or dp["to_month"]
        if from_month <= month <= to_month:
            rate = getattr(dp, "discounted_rent", None)
            if rate is None:
                rate = dp["discounted_rent"]
            return rate, True
    return agreed_rent, False


def generate_rent_periods(check_in, check_out, agreed_rent, discount_periods=(), rent_term=MONTHLY, bill_through=None):
    """
    Returns the full ordered list of RentPeriod objects for a tenancy,
    from check_in to check_out, cycling by `rent_term` (defaults to
    "monthly" for backward compatibility with any caller that doesn't
    know about room terms yet). Does not include the advance/deposit
    invoice - that is a separate, one-off charge handled by the caller.

    check_out is optional - a tenancy with no check-out date yet is
    open-ended (a month-to-month stay with no known end). For that case
    `bill_through` (normally today's date) stands in as the horizon:
    only fully-elapsed billing cycles up to that date are generated -
    billed in arrears, same as a normal tenancy - and nothing is ever
    prorated, since the tenancy hasn't actually ended. The
    still-in-progress current cycle is never billed early. If check_out
    is None and bill_through is also None there is nothing to bill up
    to, so no schedule is generated.
    """
    open_ended = check_out is None
    if open_ended:
        if bill_through is None:
            return []
        horizon = bill_through
    else:
        horizon = check_out

    if rent_term not in (DAILY, WEEKLY, MONTHLY):
        rent_term = MONTHLY

    discount_periods = list(discount_periods)
    periods = []
    n = 0
    while True:
        period_start = _cycle_start(check_in, n, rent_term)
        if period_start >= horizon:
            break
        period_end = _cycle_start(check_in, n + 1, rent_term)
        rate, discounted = _rate_for_period(period_start, agreed_rent, discount_periods)

        if open_ended:
            if period_end > horizon:
                # This cycle hasn't fully elapsed yet - arrears billing
                # only charges for a completed cycle, and an open-ended
                # stay has no end to prorate a partial one against.
                break
            due_date = period_end
            amount = round_money(rate)
            prorated = False
        elif period_end <= check_out:
            # Full cycle, billed in arrears.
            due_date = period_end
            amount = round_money(rate)
            prorated = False
        else:
            # Final, partial period - prorate by this cycle's actual length.
            cycle_days = (period_end - period_start).days
            days_stayed = (check_out - period_start).days
            # Whole dirhams, like every other invoice (see common.money).
            amount = round_money(Decimal(rate) * Decimal(days_stayed) / Decimal(cycle_days))
            due_date = check_out
            prorated = True

        label = _label_for(period_start, period_end, rent_term)
        if prorated:
            label += " (Partial)"
        if discounted:
            label += " · discounted"

        periods.append(
            RentPeriod(
                period_start=period_start,
                period_end=period_end,
                due_date=due_date,
                amount=amount,
                label=label,
                discounted=discounted,
                prorated=prorated,
            )
        )
        n += 1

    return periods


def sync_rent_schedule(tenant, today=None):
    """
    Creates/rebuilds the rent-invoice schedule (Payment rows of
    type=RENT) for `tenant` based on its *current* check_in, check_out,
    agreed_rent, discount_periods, and its room's rent_term (daily /
    weekly / monthly).

    Any existing RENT payment that already has money recorded against it
    (paid or partially paid) is left completely untouched - its amount
    and due_date stay exactly as originally billed. Every other existing
    RENT payment (fully unpaid) is deleted and the schedule is
    regenerated for the current dates/rent/discounts/term from scratch.
    New invoices are only created for periods that don't overlap what's
    already been paid, so a tenant is never billed twice for the same
    period.

    check_out is optional. While it is unset, the tenancy is open-ended
    (month-to-month with no known end) and is billed in arrears up
    through `today` (defaults to the real current date) instead of up
    through a check-out date - each cycle that has fully elapsed since
    check_in gets its own RENT invoice, and a still-in-progress cycle is
    left unbilled until it completes. Calling this again later (the
    caller is expected to do so periodically, e.g. whenever the
    receivables list is read - see PaymentViewSet.get_queryset) picks up
    any cycles that have elapsed since the last call. Once a check-out
    date is added, the schedule switches to being billed up through
    that date instead, exactly as before.
    """
    from apps.receivables.models import Payment

    existing_rent_payments = list(tenant.payments.filter(type=Payment.Type.RENT))

    kept_due_dates = set()
    cutoff = None
    to_delete_ids = []
    for payment in existing_rent_payments:
        if payment.collected_amount > 0:
            kept_due_dates.add(payment.due_date)
            if cutoff is None or payment.due_date > cutoff:
                cutoff = payment.due_date
        else:
            to_delete_ids.append(payment.id)

    if to_delete_ids:
        Payment.objects.filter(id__in=to_delete_ids).delete()

    periods = generate_rent_periods(
        tenant.check_in,
        tenant.check_out,
        tenant.agreed_rent,
        tenant.discount_periods.all(),
        rent_term=tenant.room.rent_term,
        bill_through=(today or datetime.date.today()) if tenant.check_out is None else None,
    )

    new_payments = [
        Payment(
            tenant=tenant,
            type=Payment.Type.RENT,
            amount=period.amount,
            due_date=period.due_date,
            period_label=period.label,
        )
        for period in periods
        if period.due_date not in kept_due_dates and (cutoff is None or period.due_date > cutoff)
    ]
    if new_payments:
        Payment.objects.bulk_create(new_payments)