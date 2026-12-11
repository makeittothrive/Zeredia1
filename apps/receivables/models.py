import datetime
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Sum

from apps.common.approval import ApprovalMixin, ApprovalQuerySet, ApprovalStatus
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
        indexes = [
            models.Index(fields=["due_date"], name="payment_due_date_idx"),
            models.Index(fields=["type", "due_date"], name="payment_type_due_idx"),
        ]

    def __str__(self):
        return f"{self.tenant.full_name} - {self.period_label} ({self.amount})"

    @property
    def property_id(self):
        """Payment has no direct property FK - it's reached via tenant.room.property.
        Exposed here so ScopedToOwnProperty (which does getattr(obj, "property_id"))
        can object-check a Payment the same way it checks CustomIncome/Expense."""
        return self.tenant.room.property_id

    def _tx_list(self):
        # .all() (not .aggregate/.filter) so these ride the `transactions` prefetch:
        # no extra SQL query per invoice when listing receivables.
        return list(self.transactions.all())

    @property
    def collected_amount(self):
        """Everything recorded against the invoice, pending bank entries included (the tenant HAS paid)."""
        return sum((t.amount for t in self._tx_list()), Decimal("0"))

    @property
    def approved_collected_amount(self):
        """Only approved money - this is what counts in the accounts."""
        return sum(
            (t.amount for t in self._tx_list() if t.approval_status == ApprovalStatus.APPROVED),
            Decimal("0"),
        )

    @property
    def pending_amount(self):
        """Bank money recorded but not yet approved - shown separately, not counted in the accounts."""
        return sum(
            (t.amount for t in self._tx_list() if t.approval_status == ApprovalStatus.PENDING),
            Decimal("0"),
        )

    def _bad_debt_total(self, status):
        # Reads .all() (not an aggregate) so it rides a `bad_debts` prefetch where one exists.
        return sum((b.amount for b in self.bad_debts.all() if b.status == status), Decimal("0"))

    @property
    def written_off_amount(self):
        """Amount written off as APPROVED bad debt - settles the invoice, but is NOT income."""
        return self._bad_debt_total(BadDebt.Status.APPROVED)

    @property
    def pending_bad_debt_amount(self):
        """Bad debt recorded but awaiting admin approval - the invoice is still outstanding."""
        return self._bad_debt_total(BadDebt.Status.PENDING)

    @property
    def approved_balance(self):
        """Amount still outstanding in the ACCOUNTS: pending bank payments do not reduce it yet."""
        return round_money(self.amount - self.approved_collected_amount - self.written_off_amount)

    @property
    def balance(self):
        """
        Remaining amount as a whole number (see common.money.round_money):
        a leftover of 0.33 is not a debt, so it can't leave an invoice
        "unpaid" or block check-out - matches what the UI displays.
        Approved bad debt settles part of the invoice too; pending bad debt
        does not (it only counts once an admin approves it).
        """
        return round_money(self.amount - self.collected_amount - self.written_off_amount)

    @property
    def computed_status(self):
        collected = self.collected_amount
        written_off = self.written_off_amount
        if round_money(self.amount - collected - written_off) <= 0:
            return "paid"
        if collected > 0 or written_off > 0:
            return "partial"
        return "overdue" if self.due_date < datetime.date.today() else "pending"


class BadDebt(TimeStampedModel):
    """
    Part (or all) of a rent/advance invoice the tenant will not pay, recorded
    from the Receivables "Record Payment" modals with the method "Bad Debt".

    It is NOT a PaymentTransaction on purpose: no money was received, so it
    must never feed income, reports or the dashboard's collected figures.
    It starts PENDING; only once a super admin APPROVES it (Bad Debt page) is
    the amount written off the invoice's balance (Payment.written_off_amount).
    A REJECTED entry has no effect on the invoice and is kept for the record.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        APPROVED = "approved", "Approved"
        REJECTED = "rejected", "Rejected"

    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name="bad_debts")
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    date = models.DateField(help_text="The date entered when recording the bad debt.")
    note = models.CharField(max_length=255, blank=True, help_text="Reason / remarks (optional).")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING, db_index=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    decision_note = models.CharField(max_length=255, blank=True, help_text="Reason given when rejecting.")

    class Meta:
        db_table = "receivables_bad_debt"
        ordering = ["-created_at"]
        verbose_name = "Bad Debt"
        verbose_name_plural = "Bad Debt"

    def __str__(self):
        return f"{self.payment} - bad debt {self.amount} ({self.get_status_display()})"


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


class PaymentRecordEdit(TimeStampedModel):
    """
    One manual correction made from the Payment History modal to a PAID or
    PARTIALLY PAID invoice (and/or its collection entries).

    The edit itself is written to the real Payment / PaymentTransaction rows
    (so reports, reconciliation and the dashboard reflect it); this row is the
    append-only audit trail of what changed, by whom and when.

    `before` / `after` are snapshots shaped like:
        {"period_label": str, "amount": "6500.00", "due_date": "2026-12-05",
         "transactions": [{"id": "<uuid>", "amount": "5200.00",
                           "method": "cash", "date": "2026-11-04"}]}
    """

    payment = models.ForeignKey(Payment, on_delete=models.CASCADE, related_name="record_edits")
    edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reason = models.CharField(max_length=255, blank=True, help_text="Why the record was edited (optional).")
    before = models.JSONField(help_text="Values shown before this edit.")
    after = models.JSONField(help_text="Values shown after this edit.")

    class Meta:
        db_table = "receivables_payment_record_edit"
        ordering = ["-created_at"]
        verbose_name = "Payment Record Edit"
        verbose_name_plural = "Payment Record Edits"

    def __str__(self):
        return f"Edit of {self.payment} on {self.created_at:%Y-%m-%d}"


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