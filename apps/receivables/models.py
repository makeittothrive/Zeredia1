import datetime

from django.db import models
from django.db.models import Sum

from apps.common.approval import ApprovalMixin, ApprovalQuerySet
from apps.common.models import TimeStampedModel
from apps.common.money import round_money


class PaymentMethod(models.TextChoices):
    CASH = "cash", "Cash"
    BANK = "bank", "Bank"


class Payment(TimeStampedModel):
    """
    A single receivable line - either a rent-period charge or an advance
    (security deposit) charge - owed by a Tenant. The first Advance and
    First Period payments are auto-created when a tenant is approved
    (see TenantViewSet.approve); subsequent months' rent invoices are
    created directly through this endpoint by a super_admin (there's no
    "generate next invoice" UI in the frontend, so this is the API's job).

    Status (paid / partial / pending / overdue) is always *computed* from
    the linked transactions + due_date, never stored, so it can never
    drift out of sync - mirrors the frontend's `payStatus` helper exactly.
    """

    class Type(models.TextChoices):
        RENT = "rent", "Rent"
        ADVANCE = "advance", "Advance"

    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.PROTECT,
        related_name="payments",
        help_text="Deleting a tenant with payment history is blocked - check them out instead.",
    )
    type = models.CharField(max_length=10, choices=Type.choices)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    due_date = models.DateField()
    period_label = models.CharField(max_length=100, help_text="e.g. 'May 2026', 'Advance Payment', 'Nights 1-2'.")
    period_start = models.DateField(
        null=True,
        blank=True,
        help_text="First day of the rent period this invoice covers (set by the billing engine; empty on older rows).",
    )

    class Meta:
        db_table = "receivables_payment"
        ordering = ["-due_date"]

    def __str__(self):
        return f"{self.tenant.full_name} - {self.period_label} ({self.amount})"

    @property
    def property_id(self):
        """Payment has no direct property FK - it's reached via tenant.room.property.
        Exposed here so ScopedToOwnProperty (which does getattr(obj, "property_id"))
        can object-check a Payment the same way it checks CustomIncome/Expense."""
        return self.tenant.room.property_id

    @property
    def collected_amount(self):
        """Everything recorded against the invoice, pending bank entries included (the tenant HAS paid)."""
        return self.transactions.aggregate(total=Sum("amount"))["total"] or 0

    @property
    def approved_collected_amount(self):
        """Only approved money - this is what counts in the accounts."""
        return self.transactions.approved().aggregate(total=Sum("amount"))["total"] or 0

    @property
    def pending_amount(self):
        """Bank money recorded but not yet approved - shown separately, not counted in the accounts."""
        return self.transactions.pending().aggregate(total=Sum("amount"))["total"] or 0

    @property
    def approved_balance(self):
        """Amount still outstanding in the ACCOUNTS: pending bank payments do not reduce it yet."""
        return round_money(self.amount - self.approved_collected_amount)

    @property
    def balance(self):
        """
        Remaining amount as a whole number (see common.money.round_money):
        a leftover of 0.33 is not a debt, so it can't leave an invoice
        "unpaid" or block check-out - matches what the UI displays.
        """
        return round_money(self.amount - self.collected_amount)

    @property
    def computed_status(self):
        collected = self.collected_amount
        if round_money(self.amount - collected) <= 0:
            return "paid"
        if collected > 0:
            return "partial"
        return "overdue" if self.due_date < datetime.date.today() else "pending"


class PaymentTransaction(ApprovalMixin, TimeStampedModel):
    """An individual cash/bank collection recorded against a Payment (supports partial payments)."""

    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name="transactions")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    date = models.DateField()

    objects = ApprovalQuerySet.as_manager()

    class Meta:
        db_table = "receivables_transaction"
        ordering = ["-date"]

    def __str__(self):
        return f"{self.amount} on {self.date} ({self.get_method_display()})"


class CustomIncomeCategory(TimeStampedModel):
    """
    A custom-income category (e.g. "Parking Fee", "Key Deposit"). Modeled
    as real data - same pattern as PropertyType - so a super_admin can add
    a new category without a code change.
    """

    name = models.CharField(max_length=100, unique=True)

    class Meta:
        db_table = "receivables_custom_income_category"
        ordering = ["name"]
        verbose_name = "Custom Income Category"
        verbose_name_plural = "Custom Income Categories"

    def __str__(self):
        return self.name


class CustomIncome(ApprovalMixin, TimeStampedModel):
    """
    A one-off income entry not tied to a tenancy (e.g. a parking fee, a
    late-payment surcharge, a portfolio-wide pest-control recovery charge).
    `property=None` means company-wide / not tied to a single property.
    """

    property = models.ForeignKey(
        "properties.Property",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="custom_income_entries",
        help_text="Leave blank for company-wide income not tied to one property.",
    )
    category = models.ForeignKey(CustomIncomeCategory, on_delete=models.PROTECT, related_name="incomes")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    note = models.CharField(max_length=255, blank=True)
    method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    date = models.DateField()

    objects = ApprovalQuerySet.as_manager()

    class Meta:
        db_table = "receivables_custom_income"
        ordering = ["-date"]
        verbose_name_plural = "Custom Income"

    def __str__(self):
        return f"{self.category} - {self.amount} on {self.date}"