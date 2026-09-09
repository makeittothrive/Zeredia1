from collections import defaultdict
from decimal import Decimal

from django.db.models import Sum

from apps.expenses.models import Expense, ExpenseCategory
from apps.tenants.models import Tenant

from .models import BrokerPayment, BrokerSettings


def sync_commission_expense(broker_payment):
    """
    Creates or updates the auto-generated 'Broker Commission' Expense that
    mirrors this BrokerPayment (user guide s12): recording a commission
    payment must also book it as an operating cost, against the tenant's
    property, for that month - so it correctly reduces Net Income and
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
    property_ = tenant.room.property if tenant.room_id else None
    description = f"Broker commission \u2013 {tenant.full_name}"

    if broker_payment.expense_id:
        expense = broker_payment.expense
        expense.property = property_
        expense.category = category
        expense.amount = broker_payment.amount
        expense.method = broker_payment.method
        expense.date = broker_payment.date
        expense.description = description
        expense.vendor = tenant.broker_name
        expense.save()
    else:
        expense = Expense.objects.create(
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
    if stay_days >= 365:
        return "Long stay"
    if stay_days >= 90:
        return "Mid stay"
    return None


def brokers_summary(month=None):
    """
    Groups every tenant with a broker_name into one row per broker, with
    a per-tenant commission breakdown - the exact shape the frontend's
    Brokers page renders.

    Commission rules (confirmed with the client):
    - One global rate (BrokerSettings.get_rate()) applies to every broker.
    - Commission is a one-time amount per tenancy: agreed_rent * rate.
    - It becomes "due" on the tenant's check_in date (no recurring
      monthly commission) - `month` (YYYY-MM string) only controls which
      tenants are flagged as due *this* month; it never filters out rows.
    """
    rate = BrokerSettings.get_rate()

    paid_by_tenant = dict(
        BrokerPayment.objects.values("tenant_id").annotate(total=Sum("amount")).values_list("tenant_id", "total")
    )

    tenants = (
        Tenant.objects.exclude(broker_name="")
        .select_related("room", "room__property")
        .order_by("broker_name", "-check_in")
    )

    by_broker = defaultdict(list)
    for tenant in tenants:
        commission = (tenant.agreed_rent * rate).quantize(Decimal("0.01"))
        paid = paid_by_tenant.get(tenant.id, Decimal("0")) or Decimal("0")
        balance = max(commission - paid, Decimal("0"))
        due_date = tenant.check_in
        is_due_this_month = bool(month) and due_date.strftime("%Y-%m") == month

        by_broker[tenant.broker_name].append(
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
    for broker_name, broker_tenants in by_broker.items():
        total_commission = sum((t["commission"] for t in broker_tenants), Decimal("0"))
        total_paid = sum((t["paid"] for t in broker_tenants), Decimal("0"))
        total_balance = sum((t["pendingBalance"] for t in broker_tenants), Decimal("0"))
        result.append(
            {
                "name": broker_name,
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
