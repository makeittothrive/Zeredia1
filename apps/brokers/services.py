from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum

from apps.common.approval import apply_approval_on_update, approval_fields_for
from apps.common.money import round_money
from apps.expenses.models import Expense, ExpenseCategory
from apps.tenants.models import Tenant

from .models import Broker, BrokerPayment, BrokerSettings

# Commission is only earned once the booking is approved. A checked-out
# tenant was approved earlier, so their commission is still owed.
COMMISSION_STATUSES = [Tenant.Status.ACTIVE, Tenant.Status.CHECKED_OUT]


def sync_commission_expense(broker_payment):
    """
    Creates or updates the auto-generated 'Broker Commission' Expense that
    mirrors this BrokerPayment (user guide s12): recording a commission
    payment must also book it as an operating cost, against the property
    it is paid from (BrokerPayment.property), for that month - so it correctly reduces Net Income and
    shows up in Expenses/Reports, with no separate entry needed from the
    admin. Called from BrokerPaymentViewSet on create and update.

    The category is looked up by the `is_broker_commission` flag rather
    than by name, so a rename of the seeded "Broker Commission" category
    doesn't silently break the link.
    """
    category = ExpenseCategory.objects.filter(is_broker_commission=True).first()
    if category is None:
        # Defensive only - the category is seeded by migration 0003 and
        # should always exist. Don't hard-fail recording a payment over it.
        return

    tenant = broker_payment.tenant
    # Book the expense against the property the admin chose as the payer
    # (e.g. the head-office property). Legacy payments recorded before that
    # field existed have none, so they fall back to the tenant's property.
    if broker_payment.property_id:
        property_ = broker_payment.property
    else:
        property_ = tenant.room.property if tenant.room_id else None
    description = f"Broker commission \u2013 {tenant.full_name}"
    # Bank reference typed on the payment form (None = not supplied this time).
    txn = getattr(broker_payment, "_transaction_number", None)

    if broker_payment.expense_id:
        expense = broker_payment.expense
        # Same approval rules as any other expense: a bank commission is pending
        # until approved on the Reconciliation page, and editing its amount /
        # method / date sends it back to pending.
        values = {
            "amount": broker_payment.amount,
            "method": broker_payment.method,
            "date": broker_payment.date,
        }
        if txn is not None:
            values["transaction_number"] = txn
        values = apply_approval_on_update(expense, values)
        for field, value in values.items():
            setattr(expense, field, value)
        expense.property = property_
        expense.category = category
        expense.description = description
        expense.vendor = tenant.broker_name
        expense.save()
    else:
        expense = Expense.objects.create(
            **approval_fields_for(broker_payment.method, txn or ""),
            property=property_,
            category=category,
            amount=broker_payment.amount,
            method=broker_payment.method,
            date=broker_payment.date,
            description=description,
            vendor=tenant.broker_name,
        )
        broker_payment.expense = expense
        broker_payment.save(update_fields=["expense"])


def _stay_tier(stay_days):
    """Cosmetic label only - not used in any calculation."""
    if stay_days is None:
        return None
    if stay_days >= 365:
        return "Long stay"
    if stay_days >= 90:
        return "Mid stay"
    return None


def brokers_summary(month=None):
    """
    One row per Broker - every row in the table, not just the ones with a
    booking - with a per-tenant commission breakdown for whichever tenants
    happen to be theirs. A broker with no tenancies yet still gets a row,
    just with zeroed totals and an empty tenant list, so the Brokers page
    always shows the full broker list, not only the "used" ones.

    Commission rules (confirmed with the client - see
    BrokerSettings.rate_for_tenant() for the two-condition logic):
    - Outside brokers: 10% of the tenant's first month rent - what they are
      actually charged for month one after discounts, prorated if they checked
      in mid-month (Tenant.commission_base_rent), not the room's listed rent.
    - Staff brokers: 7.5% if the tenant stays 3 months or more, else 3.5%.
    - Commission is a one-time amount per tenancy: first month rent * rate.
    - It becomes "due" on the tenant's check_in date (no recurring
      monthly commission) - `month` (YYYY-MM string) only controls which
      tenants are flagged as due *this* month; it never filters out rows.
    """
    paid_by_tenant = dict(
        BrokerPayment.objects.filter(tenant__status__in=COMMISSION_STATUSES)
        .values("tenant_id").annotate(total=Sum("amount")).values_list("tenant_id", "total")
    )

    brokers = list(Broker.objects.all().order_by("name"))

    tenants = (
        Tenant.objects.filter(broker_id__in=[b.id for b in brokers], status__in=COMMISSION_STATUSES)
        .select_related("room", "room__property", "broker")
        .prefetch_related("discount_periods", "room_shifts")  # used by commission_base_rent
        .order_by("-check_in")
    )

    by_broker_id = defaultdict(list)
    for tenant in tenants:
        rate = BrokerSettings.rate_for_tenant(tenant)
        # Whole-number money (round_money), so the commission, what's paid and
        # the pending balance are always whole and agree with the payment check.
        commission = round_money(tenant.commission_base_rent * rate)
        paid = round_money(paid_by_tenant.get(tenant.id, Decimal("0")) or Decimal("0"))
        balance = max(round_money(commission - paid), Decimal("0"))
        due_date = tenant.check_in
        is_due_this_month = bool(month) and due_date.strftime("%Y-%m") == month

        by_broker_id[tenant.broker_id].append(
            {
                "id": tenant.id,
                "name": tenant.full_name,
                "status": tenant.status,
                "propertyName": tenant.room.property.name if tenant.room and tenant.room.property else None,
                "roomNo": tenant.room.number if tenant.room else None,
                "stayDays": tenant.stay_days,
                "stayTier": _stay_tier(tenant.stay_days),
                "dueDate": due_date,
                "isDueThisMonth": is_due_this_month,
                "rate": float(rate),
                "commission": commission,
                "paid": paid,
                "pendingBalance": balance,
            }
        )

    result = []
    for broker in brokers:
        broker_tenants = by_broker_id.get(broker.id, [])
        total_commission = sum((t["commission"] for t in broker_tenants), Decimal("0"))
        total_paid = sum((t["paid"] for t in broker_tenants), Decimal("0"))
        total_balance = sum((t["pendingBalance"] for t in broker_tenants), Decimal("0"))
        result.append(
            {
                "name": broker.name,
                "isStaff": broker.is_staff,
                "tenantCount": len(broker_tenants),
                "totalCommission": total_commission,
                "paid": total_paid,
                "pendingBalance": total_balance,
                "hasDueThisMonth": any(t["isDueThisMonth"] for t in broker_tenants),
                "tenants": broker_tenants,
            }
        )

    result.sort(key=lambda b: b["name"].lower())
    return result