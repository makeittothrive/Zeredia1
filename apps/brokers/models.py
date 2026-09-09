from decimal import Decimal

from django.db import models

from apps.common.models import TimeStampedModel
from apps.receivables.models import PaymentMethod


class BrokerSettings(TimeStampedModel):
    """
    Singleton row holding the one global commission rate applied to every
    broker-referred tenancy (confirmed with the client: a single rate for
    all brokers, not per-broker or per-tenant). Kept as a DB row rather
    than a Django setting so a super_admin can change it later via the
    admin site without a redeploy.

    Commission is calculated once per tenancy as `agreed_rent * rate`,
    and becomes due on the tenant's check_in date - there is no recurring
    monthly commission.
    """

    commission_rate = models.DecimalField(
        max_digits=5,
        decimal_places=4,
        default=Decimal("0.0500"),
        help_text="Stored as a fraction, e.g. 0.0500 = 5%. Applied once to each broker-referred tenant's agreed_rent.",
    )

    class Meta:
        db_table = "brokers_settings"

    def __str__(self):
        return f"Broker commission rate: {self.commission_rate * 100}%"

    def save(self, *args, **kwargs):
        self.pk = 1  # enforce singleton
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        pass  # singleton row is never deleted

    @classmethod
    def get_rate(cls) -> Decimal:
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj.commission_rate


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
