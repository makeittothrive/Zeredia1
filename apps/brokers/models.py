import datetime
from decimal import Decimal

from django.db import models

from apps.common.models import TimeStampedModel
from apps.receivables.models import PaymentMethod


class BrokerSettings(TimeStampedModel):
    """
    Singleton row holding the broker commission rates (confirmed with the
    client - two conditions, the second one with its own two sub-cases):

    1. Outside broker (Broker.is_staff=False, i.e. not a staff member):
       `outside_broker_rate` (10%), flat - regardless of how long the
       tenant stays.
    2. Staff broker (Broker.is_staff=True):
       - `staff_long_stay_rate` (7.5%) if the tenant stays 3 months
         (STAFF_LONG_STAY_THRESHOLD_DAYS) or more.
       - `staff_short_stay_rate` (3.5%) if the tenant stays less than
         3 months.

    See `rate_for_tenant()` for how these are resolved for a given
    booking. Kept as a DB row rather than a Django setting so a
    super_admin can change any of the three rates later via the admin
    site without a redeploy.

    Commission is calculated once per tenancy as `agreed_rent * rate`
    (agreed_rent being the tenant's first month rent), and becomes due
    on the tenant's check_in date - there is no recurring monthly
    commission.
    """

    STAFF_LONG_STAY_THRESHOLD_DAYS = 90  # "3 months", matching the
    # >=90-day cutoff already used elsewhere in this app for stay tiers.

    outside_broker_rate = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        default=Decimal("0.1000"),
        help_text="Stored as a fraction, e.g. 0.1000 = 10%. Applied to the tenant's first month "
        "rent (agreed_rent) when the referring broker is an outside broker (not staff).",
    )
    staff_long_stay_rate = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        default=Decimal("0.0750"),
        help_text="Stored as a fraction, e.g. 0.0750 = 7.5%. Applied to the tenant's first month "
        "rent when the referring broker is a staff broker and the tenant stays 3 months or more.",
    )
    staff_short_stay_rate = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        default=Decimal("0.0350"),
        help_text="Stored as a fraction, e.g. 0.0350 = 3.5%. Applied to the tenant's first month "
        "rent when the referring broker is a staff broker and the tenant stays less than 3 months.",
    )

    class Meta:
        db_table = "brokers_settings"

    def __str__(self):
        return (
            f"Outside {self.outside_broker_rate * 100}% / "
            f"Staff \u22653mo {self.staff_long_stay_rate * 100}% / "
            f"Staff <3mo {self.staff_short_stay_rate * 100}%"
        )

    def save(self, *args, **kwargs):
        self.pk = 1  # enforce singleton
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        pass  # singleton row is never deleted

    @classmethod
    def get_settings(cls) -> "BrokerSettings":
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    @classmethod
    def rate_for_tenant(cls, tenant) -> Decimal:
        """
        Resolves the commission rate for `tenant`'s booking under the
        two-condition rule above.

        Staff-broker stay length uses `tenant.check_out` when it's set
        (actual stay), or - while the tenant is still checked in and has
        no check_out yet - the stay so far (today - check_in), so an
        ongoing tenancy is judged on what's known today. Nothing is
        stored, so this naturally moves from the short-stay to the
        long-stay rate as an active tenancy crosses the 3-month mark.
        """
        settings = cls.get_settings()

        if not tenant.broker_id or not tenant.broker.is_staff:
            return settings.outside_broker_rate

        if tenant.check_out:
            stay_days = (tenant.check_out - tenant.check_in).days
        else:
            stay_days = (datetime.date.today() - tenant.check_in).days

        if stay_days >= cls.STAFF_LONG_STAY_THRESHOLD_DAYS:
            return settings.staff_long_stay_rate
        return settings.staff_short_stay_rate


class Broker(TimeStampedModel):
    """
    A real, persisted broker record - one row per distinct broker name.
    Replaces the old approach of storing a free-text `broker_name` +
    recomputed `broker_is_staff` boolean directly on every Tenant row.

    Created two ways:
    - Automatically, the first time someone types a new broker name into
      a tenant booking (see get_or_create_by_name(), called from
      tenants.serializers.TenantWriteSerializer).
    - Directly, from the "Create Broker" modal on the Brokers page,
      where a super_admin sets the name and (optionally) the
      "Staff Broker" checkbox, which maps straight to `is_staff` below.

    `is_staff` lives here (not on Tenant, and no longer derived from
    accounts.User) since it describes the broker, not any one booking -
    every tenancy referred by the same broker now shares one row via
    Tenant.broker (FK), instead of each tenancy carrying its own
    possibly-stale copy of the flag.
    """

    name = models.CharField(max_length=200, unique=True)
    is_staff = models.BooleanField(
        default=False,
        help_text="True when this is a staff broker (a commission rate condition, see "
        "BrokerSettings.rate_for_tenant()) rather than an outside/free-text broker. "
        "Set directly from the Brokers page's Create Broker modal.",
    )
    user = models.OneToOneField(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="broker_profile",
        help_text="Optional link to a staff account, if this broker corresponds to one. "
        "No longer set automatically - accounts.User has no broker flag any more.",
    )

    class Meta:
        db_table = "brokers_broker"
        ordering = ["name"]

    def __str__(self):
        return self.name

    @classmethod
    def get_or_create_by_name(cls, name):
        """
        Resolves free-text broker input (from a tenant booking) to a
        Broker row, matching case-insensitively so "John" and "john"
        share one row, and creating a new (non-staff) row the first
        time a name is used. Returns None for blank input.
        """
        name = (name or "").strip()
        if not name:
            return None
        existing = cls.objects.filter(name__iexact=name).first()
        if existing:
            return existing
        return cls.objects.create(name=name)


class BrokerPayment(TimeStampedModel):
    """
    A single commission payout to a broker, recorded against the tenant
    whose booking earned it (mirrors receivables.PaymentTransaction, but
    for outgoing commission rather than incoming rent). A tenant can have
    several partial payments; the balance is always computed, never
    stored - see services.tenant_commission_summary().
    """

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.PROTECT,
        related_name="broker_payments",
        help_text="The booking this commission payout relates to. Its broker_name is who got paid.",
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    date = models.DateField()
    method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    property = models.ForeignKey(
        "properties.Property",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="broker_payments",
        help_text="The property whose books pay this commission (e.g. the head-office property). "
        "The mirrored 'Broker Commission' Expense is booked against it. Required when recording a "
        "new payment; only null on legacy rows recorded before this field existed, which fall back "
        "to the tenant's room's property.",
    )
    expense = models.OneToOneField(
        "expenses.Expense",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="broker_payment",
        help_text="The auto-created 'Broker Commission' Expense that mirrors this payment "
        "(see brokers.services.sync_commission_expense). CASCADE so deleting that Expense "
        "in the Expenses page also removes this payment, keeping the Brokers total and Net "
        "Income in agreement - matches the user guide's 'no separate delete on the Brokers "
        "page' behaviour.",
    )

    class Meta:
        db_table = "brokers_payment"
        ordering = ["-date"]

    def __str__(self):
        return f"{self.tenant.broker_name} - {self.amount} on {self.date}"
