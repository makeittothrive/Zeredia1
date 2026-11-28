from django.core.exceptions import ValidationError
from django.db import models

from apps.common.approval import ApprovalMixin, ApprovalQuerySet
from apps.common.models import TimeStampedModel


class PaymentMethod(models.TextChoices):
    """
    Duplicated (not imported) from apps.receivables on purpose - keeping
    each app's choices self-contained avoids a cross-app import for what
    is just two string constants, matching how this codebase already
    keeps apps.tenants/apps.rooms decoupled from each other's enums.
    """

    CASH = "cash", "Cash"
    BANK = "bank", "Bank"


class ExpenseCategory(TimeStampedModel):
    """
    An expense category (e.g. "Electricity", "Maintenance", "Common
    Expense", "Advance Return"). Modeled as real, listable/creatable data
    - same pattern as PropertyType/CustomIncomeCategory - rather than a
    hardcoded choices list, so a super_admin can add a new category (e.g.
    "Pest Control") at any time with no code change on either side.

    Three categories carry special behaviour, expressed as flags rather
    than by matching on `name` (which is fragile - a rename would
    silently break the logic):

    - `splits_across_properties`: this category's expenses are company-
      wide, not tied to one Property (mirrors the frontend's "Common
      Expense" category, which the frontend currently divides by a
      hardcoded 8 properties for display - the API instead computes the
      real active-property count, see Expense.get_per_property_share()).
    - `is_advance_return`: this category represents money going back out
      to a tenant (a refunded deposit), so it's tracked as an outflow
      but reported separately from operational spend, and excluded
      (never subtracted) when computing Net Income/profit - refunding a
      deposit is never a loss (user guide s2/s4).
    - `is_broker_commission`: marks the one category ("Broker Commission")
      whose entries are created/kept in sync automatically from a
      BrokerPayment rather than added by hand - see
      brokers.services.sync_commission_expense().
    """

    name = models.CharField(max_length=100, unique=True)
    splits_across_properties = models.BooleanField(
        default=False,
        help_text="Company-wide category (e.g. 'Common Expense') - entries in this "
        "category must not be tied to a single property.",
    )
    is_advance_return = models.BooleanField(
        default=False,
        help_text="Marks this as a tenant deposit refund category (e.g. 'Advance Return') "
        "- reported separately from operational expenses.",
    )
    is_broker_commission = models.BooleanField(
        default=False,
        help_text="Marks this as the broker-commission category (e.g. 'Broker Commission') "
        "- entries here are created/kept in sync automatically from a BrokerPayment.",
    )

    class Meta:
        db_table = "expenses_category"
        ordering = ["name"]
        verbose_name = "Expense Category"
        verbose_name_plural = "Expense Categories"
        constraints = [
            models.CheckConstraint(
                check=~models.Q(splits_across_properties=True, is_advance_return=True),
                name="expense_category_not_both_common_and_advance_return",
            ),
            models.CheckConstraint(
                check=~models.Q(splits_across_properties=True, is_broker_commission=True),
                name="expense_category_not_both_common_and_broker_commission",
            ),
            models.CheckConstraint(
                check=~models.Q(is_advance_return=True, is_broker_commission=True),
                name="expense_category_not_both_advance_return_and_broker_commission",
            ),
        ]

    def __str__(self):
        return self.name


class Expense(ApprovalMixin, TimeStampedModel):
    """
    A single outflow entry: an operational cost (electricity, maintenance,
    ...), a company-wide "Common Expense" (property=None, split evenly
    across active properties for display), or an "Advance Return" (a
    refunded tenant deposit, optionally linked back to the Tenant it
    belongs to).
    """

    property = models.ForeignKey(
        "properties.Property",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="expenses",
        help_text="Leave blank only for a company-wide 'Common Expense' category entry.",
    )
    category = models.ForeignKey(ExpenseCategory, on_delete=models.PROTECT, related_name="expenses")
    tenant = models.ForeignKey(
        "tenants.Tenant",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="expense_entries",
        help_text="Optional - set for 'Advance Return' entries to link the refund back to the tenancy.",
    )
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    method = models.CharField(max_length=10, choices=PaymentMethod.choices)
    description = models.CharField(max_length=255, blank=True)
    vendor = models.CharField(max_length=150, blank=True)
    date = models.DateField()

    objects = ApprovalQuerySet.as_manager()

    class Meta:
        db_table = "expenses_expense"
        ordering = ["-date"]
        indexes = [models.Index(fields=["date"], name="expense_date_idx")]

    def clean(self):
        super().clean()
        if self.category_id is None:
            return
        if self.category.splits_across_properties and self.property_id is not None:
            raise ValidationError(
                {"property": "Company-wide categories (e.g. 'Common Expense') must not be tied to a single property."}
            )
        if not self.category.splits_across_properties and self.property_id is None:
            raise ValidationError({"property": "Property is required for this category."})
        if self.tenant_id is not None and not self.category.is_advance_return:
            raise ValidationError({"tenant": "Only 'Advance Return' category entries may be linked to a tenant."})

    def __str__(self):
        return f"{self.category} - {self.amount} on {self.date}"

    def get_per_property_share(self, active_property_count):
        """
        For a company-wide (splits_across_properties) expense, returns the
        amount attributable to a single property - the same idea as the
        frontend's hardcoded "/8", but driven by the real count of active
        properties instead of a magic number. Returns the full amount
        unchanged for a normal, single-property expense.
        """
        if not self.category.splits_across_properties:
            return self.amount
        return self.amount / active_property_count if active_property_count else self.amount
    