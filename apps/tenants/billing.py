"""
The automated rent-billing engine described in the User Guide, section 8
("How rent is scheduled").

Rent is billed on a cycle that matches the room's `rent_term`
(daily / weekly / monthly), in arrears, and monthly/weekly cycles are
anchored to the CALENDAR, not to the check-in date:

- monthly: every regular period runs from the 1st of a calendar month
  to the 1st of the next, due on that next 1st. If check-in falls
  mid-month, the very first period is a short one - from the check-in
  date to the end of that same calendar month - prorated by that
  month's actual length, still due on the 1st of the following month
  (e.g. check in Sep 3rd -> first period is Sep 3-30, due Oct 1st).
  Every period after that is a full calendar month.
- weekly: identical idea, but anchored to Monday-start weeks instead of
  months - the first period runs from check-in to the following
  Monday (prorated by 7 days), due that Monday; every period after
  that is a full Monday-to-Monday week.
- daily: unchanged - each period runs from check-in to check-in + 1
  day, due on that day, repeating every day. A day has no smaller unit
  to align to, so there is nothing to calendar-align here.

If a stay ends part-way through a monthly/weekly cycle, the final
period is prorated by that cycle's *full* length (the whole month or
week, not just the days left in it) and is due on the check-out date -
except when check-out lands exactly on the last day of that calendar
unit (e.g. checking out on the 31st of a 31-day month, or on a Sunday
for a weekly room): the tenant stayed the entire unit, so that period
is billed in full, same as any other full cycle, due on the normal
next boundary. Daily periods are never prorated (each is already a
whole day).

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


def _unit_start(d, rent_term):
    """The start of the calendar unit (month, or Monday-anchored week) containing `d`."""
    if rent_term == WEEKLY:
        return d - datetime.timedelta(days=d.weekday())  # Monday = 0
    return datetime.date(d.year, d.month, 1)


def _next_unit_start(unit_start_date, rent_term):
    """The start of the calendar unit right after the one starting at `unit_start_date`."""
    if rent_term == WEEKLY:
        return unit_start_date + datetime.timedelta(weeks=1)
    return add_months(unit_start_date, 1)


def _unit_length_days(d, rent_term):
    """Total number of days in the calendar unit (month/week) containing `d`."""
    start = _unit_start(d, rent_term)
    return (_next_unit_start(start, rent_term) - start).days


def _cycle_boundary(check_in, n, rent_term):
    """
    Returns the n-th period boundary (0-indexed) for a calendar-aligned
    term (monthly/weekly). Boundary 0 is always check_in itself - period
    0 starts there even when check_in falls mid-month/mid-week, which
    is the intentional short first period. Every boundary from n=1
    onward lands exactly on a calendar-unit start (the 1st of a month,
    or a Monday), so every period after the first is a full calendar
    month/week and naturally becomes due on the 1st/a Monday.
    """
    if n == 0:
        return check_in
    first_full_start = _next_unit_start(_unit_start(check_in, rent_term), rent_term)
    if rent_term == WEEKLY:
        return first_full_start + datetime.timedelta(weeks=(n - 1))
    return add_months(first_full_start, n - 1)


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

    Monthly/weekly periods are calendar-aligned (see module docstring):
    only the first period (if check_in is mid-month/mid-week) and the
    last period (if check_out doesn't land on the unit's last day) are
    ever prorated; everything in between is a full month/week due on
    the 1st/a Monday. Daily periods are never prorated.

    check_out is optional - a tenancy with no check-out date yet is
    open-ended (a month-to-month stay with no known end). For that case
    `bill_through` (normally today's date) stands in as the horizon:
    only fully-elapsed billing cycles up to that date are generated -
    billed in arrears, same as a normal tenancy - and nothing is ever
    prorated for reaching the end of the tenancy, since it hasn't
    actually ended (a mid-unit first cycle can still be prorated for
    its short length once it has fully elapsed - see below). The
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
        if rent_term == DAILY:
            period_start = check_in + datetime.timedelta(days=n)
            period_end = period_start + datetime.timedelta(days=1)
        else:
            period_start = _cycle_boundary(check_in, n, rent_term)
            period_end = _cycle_boundary(check_in, n + 1, rent_term)

        if period_start >= horizon:
            break

        rate, discounted = _rate_for_period(period_start, agreed_rent, discount_periods)
        # True except for a first period that started mid-month/mid-week -
        # every other monthly/weekly period is, by construction, a full
        # calendar unit. Daily periods have no smaller unit to misalign to.
        start_aligned = rent_term == DAILY or period_start == _unit_start(period_start, rent_term)

        if open_ended:
            if period_end > horizon:
                # This cycle hasn't fully elapsed yet - arrears billing
                # only charges for a completed cycle.
                break
            if start_aligned:
                due_date = period_end
                amount = round_money(rate)
                prorated = False
            else:
                # The first cycle started mid-unit but has now fully
                # elapsed - bill it for its short/partial unit only,
                # still due on the normal next boundary.
                unit_days = _unit_length_days(period_start, rent_term)
                days_stayed = (period_end - period_start).days
                amount = round_money(Decimal(rate) * Decimal(days_stayed) / Decimal(unit_days))
                due_date = period_end
                prorated = True
        elif rent_term == DAILY:
            if period_end <= check_out:
                due_date = period_end
                amount = round_money(rate)
                prorated = False
            else:
                cycle_days = (period_end - period_start).days
                days_stayed = (check_out - period_start).days
                amount = round_money(Decimal(rate) * Decimal(days_stayed) / Decimal(cycle_days))
                due_date = check_out
                prorated = True
        elif check_out >= period_end:
            # The stay runs past this whole calendar unit.
            if start_aligned:
                # An ordinary full month/week, billed in arrears as usual.
                due_date = period_end
                amount = round_money(rate)
                prorated = False
            else:
                # The very first cycle: check-in was mid-unit, so this
                # slice only ever covers that partial unit, regardless of
                # how much longer the stay continues past it.
                unit_days = _unit_length_days(period_start, rent_term)
                days_stayed = (period_end - period_start).days
                amount = round_money(Decimal(rate) * Decimal(days_stayed) / Decimal(unit_days))
                due_date = period_end
                prorated = True
        else:
            # This is the terminal period - check-out falls inside it.
            unit_last_day = period_end - datetime.timedelta(days=1)
            if start_aligned and check_out == unit_last_day:
                # Check-out lands exactly on the unit's last day (e.g.
                # the 31st of a 31-day month, or a Sunday for a weekly
                # room) - the tenant stayed the whole unit, so it's
                # billed in full like any other complete cycle.
                due_date = period_end
                amount = round_money(rate)
                prorated = False
            else:
                # Prorated by the unit's full length, not just the days
                # left in this period - e.g. a check-in on the 3rd with
                # a check-out on the 20th of the same month is still
                # divided by that month's full day count. Settled on the
                # actual check-out date, which counts as an occupied day.
                unit_days = _unit_length_days(period_start, rent_term)
                days_stayed = (check_out - period_start).days + 1
                amount = round_money(Decimal(rate) * Decimal(days_stayed) / Decimal(unit_days))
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
    period. This holds regardless of *which* periods have been paid - a
    tenant can pay a later month (e.g. September) while an earlier one
    (e.g. August) is still outstanding, and August is still recreated as
    due: paying ahead never erases or hides an earlier unpaid period.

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
    to_delete_ids = []
    for payment in existing_rent_payments:
        if payment.collected_amount > 0:
            kept_due_dates.add(payment.due_date)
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
        if period.due_date not in kept_due_dates
    ]
    if new_payments:
        Payment.objects.bulk_create(new_payments)