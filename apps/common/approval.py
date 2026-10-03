"""
Bank-payment approval (reconciliation).

A cash entry hits the accounts straight away. A BANK entry is recorded as
PENDING and only counts in the accounts (reports, dashboard income/expense,
property net income, receivables totals) once an admin approves it on the
Reconciliation page. Rows that existed before this feature are APPROVED, so
historical figures do not change.

Used by PaymentTransaction, CustomIncome and Expense.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class ApprovalStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    APPROVED = "approved", "Approved"


class ApprovalQuerySet(models.QuerySet):
    def approved(self):
        return self.filter(approval_status=ApprovalStatus.APPROVED)

    def pending(self):
        return self.filter(approval_status=ApprovalStatus.PENDING)


class ApprovalMixin(models.Model):
    transaction_number = models.CharField(
        max_length=100, blank=True, help_text="Bank reference / transaction number (optional, bank payments only)."
    )
    approval_status = models.CharField(
        max_length=10, choices=ApprovalStatus.choices, default=ApprovalStatus.APPROVED, db_index=True
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    approved_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        abstract = True

    @property
    def is_approved(self):
        return self.approval_status == ApprovalStatus.APPROVED

    def approve(self, user):
        self.approval_status = ApprovalStatus.APPROVED
        self.approved_by = user
        self.approved_at = timezone.now()
        self.save(update_fields=["approval_status", "approved_by", "approved_at", "updated_at"])


def approval_fields_for(method, transaction_number=""):
    """Field values for a NEW entry: bank -> pending (+ optional reference), cash -> approved."""
    if method == "bank":
        return {"approval_status": ApprovalStatus.PENDING, "transaction_number": (transaction_number or "").strip()}
    return {"approval_status": ApprovalStatus.APPROVED, "transaction_number": ""}


def apply_approval_on_update(instance, validated_data, watched=("amount", "method", "date")):
    """
    Call from a serializer's update(): a bank entry whose amount/method/date
    was edited goes back to pending (it must be re-checked against the bank
    statement); switching to cash makes it a normal approved cash entry.
    """
    method = validated_data.get("method", instance.method)
    if method != "bank":
        validated_data["approval_status"] = ApprovalStatus.APPROVED
        validated_data["transaction_number"] = ""
        return validated_data
    changed = any(f in validated_data and validated_data[f] != getattr(instance, f) for f in watched)
    if changed:
        validated_data["approval_status"] = ApprovalStatus.PENDING
        validated_data["approved_by"] = None
        validated_data["approved_at"] = None
    if "transaction_number" in validated_data:
        validated_data["transaction_number"] = (validated_data["transaction_number"] or "").strip()
    return validated_data
