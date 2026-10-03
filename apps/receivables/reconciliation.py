"""
Bank reconciliation.

GET  /api/v1/receivables/reconciliation/?date_from=&date_to=&status=pending|approved|all&property=
POST /api/v1/receivables/reconciliation/approve/   {"items": [{"kind": "payment|income|expense", "id": "<uuid>"}]}
POST /api/v1/receivables/reconciliation/cancel/    {"items": [{"kind": "payment|income|expense", "id": "<uuid>"}]}

Every BANK entry (rent / advance collections, custom income, expenses) is
listed on the day it was RECORDED in the system (created_at, in the project
time zone) - NOT on the transaction date the staff member typed in. So a
rent of 1000 AED entered today with a transaction date of 01/10/2026 shows
up in today's reconciliation, with 01/10/2026 displayed in `date_entered`.

Approving an entry is what makes it count in the accounts (see
apps.common.approval). Only a super admin can approve.

Cancelling removes a still-PENDING bank entry as if it had never been
recorded. For a rent / advance collection that means the PaymentTransaction
is deleted, so the invoice's balance goes back up and it re-appears in the
outstanding receivables list (Payment.balance / computed_status are derived
from the transactions). An already-approved entry cannot be cancelled - it
is already in the accounts.
"""
import datetime

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import ProtectedError
from django.db.models import Q
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.approval import ApprovalStatus
from apps.common.permissions import IsSuperAdmin
from apps.expenses.models import Expense

from .models import CustomIncome, PaymentTransaction

KIND_PAYMENT, KIND_INCOME, KIND_EXPENSE = "payment", "income", "expense"


def _parse_date(raw, name, default):
    if not raw:
        return default
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        raise ValidationError({name: "Use YYYY-MM-DD."})


def _user_name(user):
    if not user:
        return None
    return user.get_full_name() or user.username


def _apply_common(qs, date_from, date_to, status):
    # __date converts created_at to the project time zone (Asia/Dubai) first.
    qs = qs.filter(method="bank", created_at__date__gte=date_from, created_at__date__lte=date_to)
    if status in (ApprovalStatus.PENDING, ApprovalStatus.APPROVED):
        qs = qs.filter(approval_status=status)
    return qs


def _row(kind, obj, name, detail, direction, property_name):
    return {
        "kind": kind,
        "id": str(obj.id),
        "direction": direction,  # "in" = money received, "out" = money paid
        "name": name,
        "detail": detail,
        "property": property_name,
        "amount": obj.amount,
        "date_entered": obj.date,  # the date the staff typed in
        "recorded_at": obj.created_at,  # the day it was recorded - what the page filters on
        "transaction_number": obj.transaction_number,
        "status": obj.approval_status,
        "approved_by": _user_name(obj.approved_by),
        "approved_at": obj.approved_at,
    }


class ReconciliationView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        today = datetime.date.today()
        date_from = _parse_date(request.query_params.get("date_from"), "date_from", today)
        date_to = _parse_date(request.query_params.get("date_to"), "date_to", date_from)
        if date_to < date_from:
            raise ValidationError({"date_to": "Must not be before date_from."})
        status = request.query_params.get("status", "all")
        property_id = request.query_params.get("property")
        user = request.user
        if not user.is_super_admin:
            property_id = user.property_id

        tx = PaymentTransaction.objects.select_related(
            "payment", "payment__tenant", "payment__tenant__room", "payment__tenant__room__property", "approved_by"
        )
        inc = CustomIncome.objects.select_related("property", "category", "approved_by")
        exp = Expense.objects.select_related("property", "category", "tenant", "approved_by")
        if property_id:
            tx = tx.filter(payment__tenant__room__property_id=property_id)
            inc = inc.filter(property_id=property_id)
            exp = exp.filter(property_id=property_id)
        elif not user.is_super_admin:  # staff without a property sees nothing
            tx, inc, exp = tx.none(), inc.none(), exp.none()
        if not user.is_super_admin:
            inc = inc.filter(Q(property_id=user.property_id) | Q(property__isnull=True))

        rows = []
        for t in _apply_common(tx, date_from, date_to, status):
            tenant = t.payment.tenant
            kind_label = "Advance" if t.payment.type == "advance" else "Rent"
            rows.append(
                _row(
                    KIND_PAYMENT,
                    t,
                    tenant.full_name,
                    f"{kind_label} - {t.payment.period_label}",
                    "in",
                    tenant.room.property.name if tenant.room_id else None,
                )
            )
        for i in _apply_common(inc, date_from, date_to, status):
            rows.append(
                _row(
                    KIND_INCOME,
                    i,
                    i.note or i.category.name,
                    f"Income - {i.category.name}",
                    "in",
                    i.property.name if i.property_id else "Company-wide",
                )
            )
        for e in _apply_common(exp, date_from, date_to, status):
            rows.append(
                _row(
                    KIND_EXPENSE,
                    e,
                    e.description or e.category.name,
                    f"Expense - {e.category.name}" + (f" ({e.vendor})" if e.vendor else ""),
                    "out",
                    e.property.name if e.property_id else "Company-wide",
                )
            )

        rows.sort(key=lambda r: r["recorded_at"], reverse=True)
        pending = [r for r in rows if r["status"] == ApprovalStatus.PENDING]
        money_in = sum(r["amount"] for r in rows if r["direction"] == "in")
        money_out = sum(r["amount"] for r in rows if r["direction"] == "out")
        return Response(
            {
                "date_from": date_from,
                "date_to": date_to,
                "summary": {
                    "count": len(rows),
                    "pending_count": len(pending),
                    "pending_in": sum(r["amount"] for r in pending if r["direction"] == "in"),
                    "pending_out": sum(r["amount"] for r in pending if r["direction"] == "out"),
                    "total_in": money_in,
                    "total_out": money_out,
                },
                "results": rows,
            }
        )


class ReconciliationApproveView(APIView):
    permission_classes = [IsAuthenticated, IsSuperAdmin]

    MODELS = {KIND_PAYMENT: PaymentTransaction, KIND_INCOME: CustomIncome, KIND_EXPENSE: Expense}

    def post(self, request):
        items = request.data.get("items")
        if items is None and request.data.get("kind"):
            items = [{"kind": request.data.get("kind"), "id": request.data.get("id")}]
        if not items:
            raise ValidationError({"items": "At least one item is required."})

        approved = 0
        with transaction.atomic():
            for item in items:
                model = self.MODELS.get(item.get("kind"))
                if model is None:
                    raise ValidationError({"items": "kind must be payment, income or expense."})
                try:
                    obj = model.objects.select_for_update().get(pk=item.get("id"), method="bank")
                except (model.DoesNotExist, ValueError, TypeError, DjangoValidationError):
                    raise ValidationError({"items": f"Bank entry {item.get('id')} not found."})
                if obj.approval_status != ApprovalStatus.APPROVED:
                    obj.approve(request.user)
                    approved += 1
        return Response({"approved": approved})


class ReconciliationCancelView(APIView):
    """Cancel pending bank entries (super admin only). All-or-nothing."""

    permission_classes = [IsAuthenticated, IsSuperAdmin]

    MODELS = ReconciliationApproveView.MODELS

    def post(self, request):
        items = request.data.get("items")
        if items is None and request.data.get("kind"):
            items = [{"kind": request.data.get("kind"), "id": request.data.get("id")}]
        if not items:
            raise ValidationError({"items": "At least one item is required."})

        cancelled = 0
        with transaction.atomic():
            for item in items:
                model = self.MODELS.get(item.get("kind"))
                if model is None:
                    raise ValidationError({"items": "kind must be payment, income or expense."})
                try:
                    obj = model.objects.select_for_update().get(pk=item.get("id"), method="bank")
                except (model.DoesNotExist, ValueError, TypeError, DjangoValidationError):
                    raise ValidationError({"items": f"Bank entry {item.get('id')} not found."})
                if obj.approval_status != ApprovalStatus.PENDING:
                    raise ValidationError({"items": "Only pending entries can be cancelled - this one is already approved."})
                try:
                    # Deleting the PaymentTransaction is what restores the invoice:
                    # its balance goes back up and it returns to the receivables list.
                    obj.delete()
                except ProtectedError:
                    raise ValidationError({"items": "This entry is linked to other records and cannot be cancelled."})
                cancelled += 1
        return Response({"cancelled": cancelled})
