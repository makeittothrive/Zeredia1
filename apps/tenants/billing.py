"""
The automated rent-billing engine described in the User Guide, section 8
("How rent is scheduled").

Rent is billed on a cycle that matches the room's `rent_term`
(daily / weekly / monthly). Monthly rent is billed UP FRONT, in the
same month it covers; weekly and daily rent are still billed in arrears.

- monthly (billed in advance, calendar-aligned):
  * Every calendar month gets one invoice for that month, due on the
    5th of that same month (RENT_DUE_DAY). Paying on or before the 5th
    is on time; from the 6th the invoice shows as overdue.
  * First month, check-in on/before the 5th: prorated for the days from
    check-in to month end (by that month's actual length), due on the
    5th. Check-in on the 1st is simply a full month.
  * First month, check-in AFTER the 5th: same proration, but due on the
    check-in date itself (collected the day the tenant arrives).
  * Check-out mid-month (even before the 5th): the month is billed in
    full from the 1st, so the invoice stays at its full amount -
    nothing is refunded or re-prorated.
  * No invoice is created for a month that hasn't started yet, so an
    open-ended stay always has an invoice for the current month.
- weekly (in arrears, unchanged): anchored to Monday-start weeks instead of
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
import re
import threading
from dataclasses import dataclass, replace
from decimal import Decimal

from apps.common.money import round_money

DAILY = "daily"
WEEKLY = "weekly"
MONTHLY = "monthly"

# Monthly rent is due on this day of the month it covers; after it, overdue.
RENT_DUE_DAY = 5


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


@dataclass(frozen=True)
class RentChange:
    """
    A rent re-basing that takes effect part-way through a tenancy (today:
    a room shift into a room with a different rent). Every rent period
    that STARTS on/after `effective_date` is charged `rent` (and checked
    against `discount_periods`) instead of the tenancy's original agreed
    rent / discount schedule. Periods that started earlier are untouched,
    so already-issued invoices are never re-priced.
    """

    effective_date: datetime.date
    rent: Decimal
    discount_periods: tuple = ()


def _rate_for_period(period_start, agreed_rent, discount_periods, rent_changes=()):
    """
    discount_periods: iterable of objects/dicts with from_month, to_month
    (both the 1st of a calendar month) and discounted_rent. The period
    is discounted if the calendar month it *starts* in falls within any
    window. This is independent of rent_term - a daily or weekly rent
    period is still checked against the calendar month it starts in.

    rent_changes: optional RentChange list. The latest change whose
    effective_date is on/before `period_start` replaces both the base rent
    and the discount schedule for that period.
    """
    for change in sorted(rent_changes, key=lambda c: c.effective_date):
        if change.effective_date <= period_start:
            agreed_rent = change.rent
            discount_periods = change.discount_periods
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


def _monthly_due_date(period_start):
    """
    Due date of a monthly period: the 5th of its month. A first period
    that starts after the 5th (check-in on the 6th or later) is due on
    the check-in day itself, so rent is collected when the tenant arrives.
    """
    fifth = datetime.date(period_start.year, period_start.month, RENT_DUE_DAY)
    return max(period_start, fifth)


def _generate_monthly_periods(check_in, check_out, agreed_rent, discount_periods, bill_through, rent_changes=()):
    """Monthly rent billed up front - see the module docstring for the rules."""
    open_ended = check_out is None
    if open_ended and bill_through is None:
        return []

    periods = []
    n = 0
    while True:
        period_start = _cycle_boundary(check_in, n, MONTHLY)
        period_end = _cycle_boundary(check_in, n + 1, MONTHLY)

        if open_ended:
            # Billed up front: a month is billed as soon as it has begun.
            if period_start > bill_through:
                break
        elif period_start >= check_out:
            break

        rate, discounted = _rate_for_period(period_start, agreed_rent, discount_periods, rent_changes)
        unit_days = _unit_length_days(period_start, MONTHLY)
        due_date = _monthly_due_date(period_start)

        if period_start != _unit_start(period_start, MONTHLY):
            # First month, check-in mid-month: prorated to month end.
            days = (period_end - period_start).days
            amount = round_money(Decimal(rate) * Decimal(days) / Decimal(unit_days))
            prorated = True
        else:
            amount = round_money(rate)
            prorated = False

        # A check-out inside the month never changes the invoice: the month
        # is billed in full from the 1st (even if the tenant leaves before
        # the 5th) and nothing is refunded or re-prorated. Only the very
        # first month can be prorated (mid-month check-in, handled above).

        label = _label_for(period_start, period_end, MONTHLY)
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


def apply_first_month_override(periods, first_month_rent, rent_term):
    """
    Replaces the amount of the FIRST rent period with `first_month_rent`
    (monthly rooms only). Every other period is left exactly as generated,
    so the override never leaks into month two onwards. No-op when the
    override is None, the term isn't monthly, or there are no periods.
    """
    if first_month_rent is None or rent_term != MONTHLY or not periods:
        return list(periods)
    periods = list(periods)
    periods[0] = replace(periods[0], amount=round_money(first_month_rent))
    return periods


def generate_rent_periods(
    check_in, check_out, agreed_rent, discount_periods=(), rent_term=MONTHLY, bill_through=None, rent_changes=()
):
    """
    Returns the full ordered list of RentPeriod objects for a tenancy,
    from check_in to check_out, cycling by `rent_term` (defaults to
    "monthly" for backward compatibility with any caller that doesn't
    know about room terms yet). Does not include the advance/deposit
    invoice - that is a separate, one-off charge handled by the caller.

    MONTHLY rooms are billed up front and handled by
    _generate_monthly_periods (rules in the module docstring).

    Weekly periods are calendar-aligned and billed in arrears: only the
    first period (if check_in is mid-week) and the last period (if
    check_out doesn't land on the week's last day) are ever prorated;
    everything in between is a full week due on a Monday. Daily periods
    are never prorated.

    check_out is optional - a tenancy with no check-out date yet is
    open-ended (a stay with no known end). For that case `bill_through`
    (normally today's date) stands in as the horizon. Monthly: every
    month that has begun by then is billed. Weekly/daily: only
    fully-elapsed cycles are generated (arrears), never prorated for
    reaching the end of a tenancy that hasn't ended. If check_out is
    None and bill_through is also None there is nothing to bill up to,
    so no schedule is generated.

    `rent_changes` (optional list of RentChange) re-bases the rent mid-
    tenancy - used by room shifts into a room with a different rent. See
    RentChange / _rate_for_period.
    """
    if rent_term not in (DAILY, WEEKLY, MONTHLY):
        rent_term = MONTHLY

    if rent_term == MONTHLY:
        return _generate_monthly_periods(
            check_in, check_out, agreed_rent, list(discount_periods), bill_through, list(rent_changes)
        )

    open_ended = check_out is None
    if open_ended:
        if bill_through is None:
            return []
        horizon = bill_through
    else:
        horizon = check_out

    discount_periods = list(discount_periods)
    rent_changes = list(rent_changes)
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

        rate, discounted = _rate_for_period(period_start, agreed_rent, discount_periods, rent_changes)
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


_LABEL_MONTH_RE = re.compile(r"^([A-Za-z]+) (\d{4})")


def _payment_month(payment):
    """(year, month) a rent Payment covers: its stored period_start, else parsed from a 'September 2026 ...' label."""
    if payment.period_start:
        return (payment.period_start.year, payment.period_start.month)
    m = _LABEL_MONTH_RE.match(payment.period_label or "")
    if m:
        try:
            parsed = datetime.datetime.strptime(f"{m.group(1)} {m.group(2)}", "%B %Y")
            return (parsed.year, parsed.month)
        except ValueError:
            return None
    return None


def shift_rent_change(shift):
    """RentChange for one TenantRoomShift, or None for a legacy shift that never recorded a rent."""
    if shift.new_rent is None:
        return None
    discounts = []
    for d in shift.discount_periods or []:
        discounts.append(
            {
                "from_month": datetime.date.fromisoformat(d["from_month"]),
                "to_month": datetime.date.fromisoformat(d["to_month"]),
                "discounted_rent": Decimal(str(d["discounted_rent"])),
            }
        )
    return RentChange(shift.shift_date, shift.new_rent, tuple(discounts))


def rent_changes_for(tenant, extra=()):
    """
    Rent re-basings that apply to `tenant`: one per non-cancelled room shift
    (scheduled ones are included, so a future-dated move is already priced in
    the schedule). `extra` lets the shift preview add a hypothetical one.
    """
    changes = []
    for shift in tenant.room_shifts.all():
        if shift.status == "cancelled":
            continue
        change = shift_rent_change(shift)
        if change is not None:
            changes.append(change)
    changes.extend(extra)
    return changes


def rent_in_effect(tenant, on_date):
    """Base rent (before month discounts) charged for periods starting on `on_date`."""
    rent = tenant.agreed_rent
    for change in sorted(rent_changes_for(tenant), key=lambda c: c.effective_date):
        if change.effective_date <= on_date:
            rent = change.rent
    return rent


# True while a sync is running in this thread. The sync itself deletes/creates Payment rows; the
# signals in apps/tenants/signals.py (which clear Tenant.rent_synced_through when billing-relevant
# data changes elsewhere) must ignore those writes, or every sync would invalidate itself.
_sync_state = threading.local()


def sync_in_progress():
    return getattr(_sync_state, "depth", 0) > 0


def sync_rent_schedule(tenant, today=None):
    """
    Public entry point. Runs the real sync inside a transaction while holding
    a row lock on the tenant, so two syncs for the SAME tenant (two overlapping
    receivables list reads, a list read during an edit/approve, two browser
    tabs...) run one after the other instead of both seeing "period missing"
    and both creating the same invoice. The second caller waits, then sees the
    first one's committed rows and creates nothing. (Row locks are a no-op on
    SQLite - use Postgres in production; the duplicate cleanup command
    `dedupe_payments` repairs anything created before this guard.)

    See _sync_rent_schedule_locked for what the sync itself does.
    """
    from django.db import transaction

    from apps.tenants.models import Tenant

    with transaction.atomic():
        Tenant.objects.select_for_update().filter(pk=tenant.pk).first()
        _sync_state.depth = getattr(_sync_state, "depth", 0) + 1
        try:
            result = _sync_rent_schedule_locked(tenant, today=today)
        finally:
            _sync_state.depth -= 1
        if tenant.check_out is None:
            real_today = datetime.date.today()
            sync_date = today or real_today
            # A sync run "as of" a FUTURE date (Receivables' bill_through filter) only previews
            # extra invoices; the next normal read must still re-sync to the real today so those
            # unpaid future invoices are dropped again, exactly as before. So don't record it.
            synced_through = sync_date if sync_date <= real_today else None
            # update() on purpose: leaves updated_at alone. Lets read views skip this tenant until tomorrow.
            Tenant.objects.filter(pk=tenant.pk).update(rent_synced_through=synced_through)
        return result


def _sync_rent_schedule_locked(tenant, today=None):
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
    (month-to-month with no known end) and is billed up through `today`
    (defaults to the real current date) instead of up through a
    check-out date. Monthly rooms are billed up front, so the current
    month already has its invoice; weekly/daily rooms are billed in
    arrears, one invoice per fully elapsed cycle. Calling this again
    later (the caller is expected to do so periodically, e.g. whenever the
    receivables list is read - see PaymentViewSet.get_queryset) picks up
    any cycles that have elapsed since the last call. Once a check-out
    date is added, the schedule switches to being billed up through
    that date instead, exactly as before.
    """
    from apps.receivables.models import Payment
    from apps.tenants.models import TenantDiscountPeriod

    existing_rent_payments = list(tenant.payments.filter(type=Payment.Type.RENT))

    kept_due_dates = set()
    kept_months = set()
    unpaid_payments = []
    for payment in existing_rent_payments:
        # An invoice with money on it - or a bad debt recorded / approved against
        # it - is part of the books and must never be deleted and re-created.
        has_live_bad_debt = any(b.status != "rejected" for b in payment.bad_debts.all())
        if payment.collected_amount > 0 or has_live_bad_debt:
            kept_due_dates.add(payment.due_date)
            month = _payment_month(payment)
            if month:
                kept_months.add(month)
        else:
            unpaid_payments.append(payment)

    # Open-ended tenancy: never let a sync with a SHORT horizon (a plain edit, the
    # dashboard, a receivables read without a date filter - all use today) delete
    # the unpaid invoices a sync with a LONGER horizon already created for later
    # months. Otherwise they are deleted and re-created (new ids) by whichever
    # sync runs next, and a paginated receivables read that straddles two syncs
    # sees the same month twice. So the horizon is at least the last invoice that
    # exists; those invoices are re-priced in place, keeping their ids.
    bill_through = None
    if tenant.check_out is None:
        bill_through = today or datetime.date.today()
        for payment in existing_rent_payments:
            start = payment.period_start
            if start is None:
                month = _payment_month(payment)
                start = datetime.date(month[0], month[1], 1) if month else None
            if start is not None and start + datetime.timedelta(days=1) > bill_through:
                bill_through = start + datetime.timedelta(days=1)

    periods = apply_first_month_override(
        generate_rent_periods(
            tenant.check_in,
            tenant.check_out,
            tenant.agreed_rent,
            # Fresh query on purpose: `tenant.discount_periods.all()` can return a
            # stale prefetched copy (the tenant viewset prefetches it) right after an edit.
            TenantDiscountPeriod.objects.filter(tenant_id=tenant.pk),
            rent_term=tenant.room.rent_term,
            bill_through=bill_through,
            rent_changes=rent_changes_for(tenant),
        ),
        tenant.first_month_rent,
        tenant.room.rent_term,
    )

    # A period already paid (fully or partly) is never billed again.
    # Matched by calendar month as well as due date, because monthly
    # due dates moved from "1st of next month" to "5th of the same
    # month" and invoices paid under the old rule must still count.
    wanted_periods = [
        period
        for period in periods
        if period.due_date not in kept_due_dates
        and (period.period_start.year, period.period_start.month) not in kept_months
    ]

    # Reuse (update in place) every unpaid invoice that still has a matching
    # period, so its id stays stable. Deleting and re-creating them on every
    # sync made ids go stale between a list read and a record-payment call
    # ("No Payment matches the given query"). Only invoices with no matching
    # period any more are deleted, and only genuinely new periods are created.
    unpaid_by_due = {}
    for payment in unpaid_payments:
        unpaid_by_due.setdefault(payment.due_date, []).append(payment)

    to_create = []
    to_update = []
    for period in wanted_periods:
        bucket = unpaid_by_due.get(period.due_date)
        if bucket:
            payment = bucket.pop(0)
            if (
                payment.amount != period.amount
                or payment.period_label != period.label
                or payment.period_start != period.period_start
            ):
                payment.amount = period.amount
                payment.period_label = period.label
                payment.period_start = period.period_start
                to_update.append(payment)
        else:
            to_create.append(
                Payment(
                    tenant=tenant,
                    type=Payment.Type.RENT,
                    amount=period.amount,
                    due_date=period.due_date,
                    period_label=period.label,
                    period_start=period.period_start,
                )
            )

    to_delete_ids = [payment.id for bucket in unpaid_by_due.values() for payment in bucket]
    if to_delete_ids:
        Payment.objects.filter(id__in=to_delete_ids).delete()
    if to_update:
        Payment.objects.bulk_update(to_update, ["amount", "period_label", "period_start"])
    if to_create:
        # ignore_conflicts: if a parallel sync already created the same period,
        # the unique constraint skips ours instead of making a duplicate invoice.
        Payment.objects.bulk_create(to_create, ignore_conflicts=True)


# =============================================================================
# LEGACY BILLING (previous behaviour) - kept as comments for reference only.
#
# Old rule: monthly rent was calculated at the END of the month and billed in
# arrears, due on the 1st of the NEXT month (check in Sep 3rd -> Sep 3-30 is
# due Oct 1st).
#
# To go back to it: delete the active `generate_rent_periods`,
# `_generate_monthly_periods`, `_monthly_due_date`, `_payment_month` and
# `sync_rent_schedule` above, uncomment the two functions below, and
# `RentPeriod` / helpers stay as they are. (The extra `period_start` column on
# Payment is harmless and can stay.) Then run `resync_rent_schedules`.
# =============================================================================
#
# --- Old docstring (rules) ---
# """
# Rent is billed on a cycle that matches the room's `rent_term`
# (daily / weekly / monthly), in arrears, and monthly/weekly cycles are
# anchored to the CALENDAR, not to the check-in date:
#
# - monthly: every regular period runs from the 1st of a calendar month
#   to the 1st of the next, due on that next 1st. If check-in falls
#   mid-month, the very first period is a short one - from the check-in
#   date to the end of that same calendar month - prorated by that
#   month's actual length, still due on the 1st of the following month
#   (e.g. check in Sep 3rd -> first period is Sep 3-30, due Oct 1st).
#   Every period after that is a full calendar month.
# - weekly: identical idea, but anchored to Monday-start weeks instead of
#   months - the first period runs from check-in to the following
#   Monday (prorated by 7 days), due that Monday; every period after
#   that is a full Monday-to-Monday week.
# - daily: unchanged - each period runs from check-in to check-in + 1
#   day, due on that day, repeating every day. A day has no smaller unit
#   to align to, so there is nothing to calendar-align here.
#
# If a stay ends part-way through a monthly/weekly cycle, the final
# period is prorated by that cycle's *full* length (the whole month or
# week, not just the days left in it) and is due on the check-out date -
# except when check-out lands exactly on the last day of that calendar
# unit (e.g. checking out on the 31st of a 31-day month, or on a Sunday
# for a weekly room): the tenant stayed the entire unit, so that period
# is billed in full, same as any other full cycle, due on the normal
# next boundary. Daily periods are never prorated (each is already a
# whole day).
# """
#
# --- Old generate_rent_periods ---
# def generate_rent_periods(check_in, check_out, agreed_rent, discount_periods=(), rent_term=MONTHLY, bill_through=None):
#     """
#     Returns the full ordered list of RentPeriod objects for a tenancy,
#     from check_in to check_out, cycling by `rent_term` (defaults to
#     "monthly" for backward compatibility with any caller that doesn't
#     know about room terms yet). Does not include the advance/deposit
#     invoice - that is a separate, one-off charge handled by the caller.
#
#     Monthly/weekly periods are calendar-aligned (see module docstring):
#     only the first period (if check_in is mid-month/mid-week) and the
#     last period (if check_out doesn't land on the unit's last day) are
#     ever prorated; everything in between is a full month/week due on
#     the 1st/a Monday. Daily periods are never prorated.
#
#     check_out is optional - a tenancy with no check-out date yet is
#     open-ended (a month-to-month stay with no known end). For that case
#     `bill_through` (normally today's date) stands in as the horizon:
#     only fully-elapsed billing cycles up to that date are generated -
#     billed in arrears, same as a normal tenancy - and nothing is ever
#     prorated for reaching the end of the tenancy, since it hasn't
#     actually ended (a mid-unit first cycle can still be prorated for
#     its short length once it has fully elapsed - see below). The
#     still-in-progress current cycle is never billed early. If check_out
#     is None and bill_through is also None there is nothing to bill up
#     to, so no schedule is generated.
#     """
#     open_ended = check_out is None
#     if open_ended:
#         if bill_through is None:
#             return []
#         horizon = bill_through
#     else:
#         horizon = check_out
#
#     if rent_term not in (DAILY, WEEKLY, MONTHLY):
#         rent_term = MONTHLY
#
#     discount_periods = list(discount_periods)
#     periods = []
#     n = 0
#     while True:
#         if rent_term == DAILY:
#             period_start = check_in + datetime.timedelta(days=n)
#             period_end = period_start + datetime.timedelta(days=1)
#         else:
#             period_start = _cycle_boundary(check_in, n, rent_term)
#             period_end = _cycle_boundary(check_in, n + 1, rent_term)
#
#         if period_start >= horizon:
#             break
#
#         rate, discounted = _rate_for_period(period_start, agreed_rent, discount_periods)
#         # True except for a first period that started mid-month/mid-week -
#         # every other monthly/weekly period is, by construction, a full
#         # calendar unit. Daily periods have no smaller unit to misalign to.
#         start_aligned = rent_term == DAILY or period_start == _unit_start(period_start, rent_term)
#
#         if open_ended:
#             if period_end > horizon:
#                 # This cycle hasn't fully elapsed yet - arrears billing
#                 # only charges for a completed cycle.
#                 break
#             if start_aligned:
#                 due_date = period_end
#                 amount = round_money(rate)
#                 prorated = False
#             else:
#                 # The first cycle started mid-unit but has now fully
#                 # elapsed - bill it for its short/partial unit only,
#                 # still due on the normal next boundary.
#                 unit_days = _unit_length_days(period_start, rent_term)
#                 days_stayed = (period_end - period_start).days
#                 amount = round_money(Decimal(rate) * Decimal(days_stayed) / Decimal(unit_days))
#                 due_date = period_end
#                 prorated = True
#         elif rent_term == DAILY:
#             if period_end <= check_out:
#                 due_date = period_end
#                 amount = round_money(rate)
#                 prorated = False
#             else:
#                 cycle_days = (period_end - period_start).days
#                 days_stayed = (check_out - period_start).days
#                 amount = round_money(Decimal(rate) * Decimal(days_stayed) / Decimal(cycle_days))
#                 due_date = check_out
#                 prorated = True
#         elif check_out >= period_end:
#             # The stay runs past this whole calendar unit.
#             if start_aligned:
#                 # An ordinary full month/week, billed in arrears as usual.
#                 due_date = period_end
#                 amount = round_money(rate)
#                 prorated = False
#             else:
#                 # The very first cycle: check-in was mid-unit, so this
#                 # slice only ever covers that partial unit, regardless of
#                 # how much longer the stay continues past it.
#                 unit_days = _unit_length_days(period_start, rent_term)
#                 days_stayed = (period_end - period_start).days
#                 amount = round_money(Decimal(rate) * Decimal(days_stayed) / Decimal(unit_days))
#                 due_date = period_end
#                 prorated = True
#         else:
#             # This is the terminal period - check-out falls inside it.
#             unit_last_day = period_end - datetime.timedelta(days=1)
#             if start_aligned and check_out == unit_last_day:
#                 # Check-out lands exactly on the unit's last day (e.g.
#                 # the 31st of a 31-day month, or a Sunday for a weekly
#                 # room) - the tenant stayed the whole unit, so it's
#                 # billed in full like any other complete cycle.
#                 due_date = period_end
#                 amount = round_money(rate)
#                 prorated = False
#             else:
#                 # Prorated by the unit's full length, not just the days
#                 # left in this period - e.g. a check-in on the 3rd with
#                 # a check-out on the 20th of the same month is still
#                 # divided by that month's full day count. Settled on the
#                 # actual check-out date, which counts as an occupied day.
#                 unit_days = _unit_length_days(period_start, rent_term)
#                 days_stayed = (check_out - period_start).days + 1
#                 amount = round_money(Decimal(rate) * Decimal(days_stayed) / Decimal(unit_days))
#                 due_date = check_out
#                 prorated = True
#
#         label = _label_for(period_start, period_end, rent_term)
#         if prorated:
#             label += " (Partial)"
#         if discounted:
#             label += " · discounted"
#
#         periods.append(
#             RentPeriod(
#                 period_start=period_start,
#                 period_end=period_end,
#                 due_date=due_date,
#                 amount=amount,
#                 label=label,
#                 discounted=discounted,
#                 prorated=prorated,
#             )
#         )
#         n += 1
#
#     return periods
#
# --- Old sync_rent_schedule ---
# def sync_rent_schedule(tenant, today=None):
#     """
#     Creates/rebuilds the rent-invoice schedule (Payment rows of
#     type=RENT) for `tenant` based on its *current* check_in, check_out,
#     agreed_rent, discount_periods, and its room's rent_term (daily /
#     weekly / monthly).
#
#     Any existing RENT payment that already has money recorded against it
#     (paid or partially paid) is left completely untouched - its amount
#     and due_date stay exactly as originally billed. Every other existing
#     RENT payment (fully unpaid) is deleted and the schedule is
#     regenerated for the current dates/rent/discounts/term from scratch.
#     New invoices are only created for periods that don't overlap what's
#     already been paid, so a tenant is never billed twice for the same
#     period. This holds regardless of *which* periods have been paid - a
#     tenant can pay a later month (e.g. September) while an earlier one
#     (e.g. August) is still outstanding, and August is still recreated as
#     due: paying ahead never erases or hides an earlier unpaid period.
#
#     check_out is optional. While it is unset, the tenancy is open-ended
#     (month-to-month with no known end) and is billed in arrears up
#     through `today` (defaults to the real current date) instead of up
#     through a check-out date - each cycle that has fully elapsed since
#     check_in gets its own RENT invoice, and a still-in-progress cycle is
#     left unbilled until it completes. Calling this again later (the
#     caller is expected to do so periodically, e.g. whenever the
#     receivables list is read - see PaymentViewSet.get_queryset) picks up
#     any cycles that have elapsed since the last call. Once a check-out
#     date is added, the schedule switches to being billed up through
#     that date instead, exactly as before.
#     """
#     from apps.receivables.models import Payment
#
#     existing_rent_payments = list(tenant.payments.filter(type=Payment.Type.RENT))
#
#     kept_due_dates = set()
#     to_delete_ids = []
#     for payment in existing_rent_payments:
#         if payment.collected_amount > 0:
#             kept_due_dates.add(payment.due_date)
#         else:
#             to_delete_ids.append(payment.id)
#
#     if to_delete_ids:
#         Payment.objects.filter(id__in=to_delete_ids).delete()
#
#     periods = generate_rent_periods(
#         tenant.check_in,
#         tenant.check_out,
#         tenant.agreed_rent,
#         tenant.discount_periods.all(),
#         rent_term=tenant.room.rent_term,
#         bill_through=(today or datetime.date.today()) if tenant.check_out is None else None,
#     )
#
#     new_payments = [
#         Payment(
#             tenant=tenant,
#             type=Payment.Type.RENT,
#             amount=period.amount,
#             due_date=period.due_date,
#             period_label=period.label,
#         )
#         for period in periods
#         if period.due_date not in kept_due_dates
#     ]
#     if new_payments:
#         Payment.objects.bulk_create(new_payments)