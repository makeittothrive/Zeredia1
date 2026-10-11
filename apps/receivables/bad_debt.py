"""
Bad debt.

GET  /api/v1/receivables/bad-debt/?status=pending|approved|rejected|all&property=&q=&date_from=&date_to=
POST /api/v1/receivables/bad-debt/approve/  {"ids": ["<uuid>", ...]}          (super admin)
POST /api/v1/receivables/bad-debt/reject/   {"ids": [...], "reason": "..."}   (super admin)

A bad debt is recorded from the Receivables "Record Payment" modals (method
"Bad Debt") and starts PENDING. No money is received, so it never counts as
income anywhere. Approving it writes the amount off the invoice's balance
(Payment.written_off_amount); rejecting it leaves the invoice untouched. Only
pending entries can be approved or rejected. Staff see their own property's
entries read-only.
"""
import datetime

from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.common.permissions import IsSuperAdmin

from .models import BadDebt


def _parse_date(raw, name):
    if not raw:
        return None
    try:
        return datetime.date.fromisoformat(raw)
    except ValueError:
        raise ValidationError({name: "Use YYYY-MM-DD."})


def _user_name(user):
    if not user:
        return None
    return user.get_full_name() or user.username


def _row(b):
    payment = b.payment
    tenant = payment.tenant
    room = tenant.room
    return {
        "id": str(b.id),
        "status": b.status,
        "amount": b.amount,
        "date": b.date,
        "note": b.note,
        "recorded_at": b.created_at,
        "recorded_by": _user_name(b.recorded_by),
        "decided_by": _user_name(b.decided_by),
        "decided_at": b.decided_at,
        "decision_note": b.decision_note,
        "tenant_id": str(tenant.id),
        "tenant_name": tenant.full_name,
        "room_number": room.number if room else None,
        "property_id": str(room.property_id) if room else None,
        "property": room.property.name if room else None,
        "payment_id": str(payment.id),
        "payment_type": payment.type,
        "period_label": payment.period_label,
        "invoice_amount": payment.amount,
        "invoice_balance": payment.balance,
    }


class BadDebtListView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        qs = BadDebt.objects.select_related(
            "payment",
            "payment__tenant",
            "payment__tenant__room",
            "payment__tenant__room__property",
            "recorded_by",
            "decided_by",
        ).prefetch_related("payment__transactions", "payment__bad_debts")

        property_id = request.query_params.get("property")
        if not user.is_super_admin:
            property_id = user.property_id
            if not property_id:  # staff without a property sees nothing
                qs = qs.none()
        if property_id:
            qs = qs.filter(payment__tenant__room__property_id=property_id)

        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(payment__tenant__full_name__icontains=q)
        date_from = _parse_date(request.query_params.get("date_from"), "date_from")
        date_to = _parse_date(request.query_params.get("date_to"), "date_to")
        if date_from:
            qs = qs.filter(date__gte=date_from)
        if date_to:
            qs = qs.filter(date__lte=date_to)

        # Summary covers the whole filtered set, whatever status tab is open.
        everything = list(qs)
        summary = {"pending_count": 0, "pending_amount": 0, "approved_count": 0, "approved_amount": 0,
                   "rejected_count": 0, "rejected_amount": 0}
        for b in everything:
            summary[f"{b.status}_count"] += 1
            summary[f"{b.status}_amount"] += b.amount

        status = request.query_params.get("status", "all")
        if status in (BadDebt.Status.PENDING, BadDebt.Status.APPROVED, BadDebt.Status.REJECTED):
            everything = [b for b in everything if b.status == status]
        return Response({"summary": summary, "results": [_row(b) for b in everything]})


class _DecideView(APIView):
    permission_classes = [IsAuthenticated, IsSuperAdmin]

    def _locked_pending(self, request):
        ids = request.data.get("ids")
        if ids is None and request.data.get("id"):
            ids = [request.data.get("id")]
        if not ids:
            raise ValidationError({"ids": "At least one bad-debt entry is required."})
        rows = []
        for pk in ids:
            try:
                b = BadDebt.objects.select_for_update().select_related("payment").get(pk=pk)
            except (BadDebt.DoesNotExist, ValueError, TypeError, DjangoValidationError):
                raise ValidationError({"ids": f"Bad-debt entry {pk} not found."})
            if b.status != BadDebt.Status.PENDING:
                raise ValidationError({"ids": f"Only pending entries can be decided - one is already {b.status}."})
            rows.append(b)
        return rows


class BadDebtApproveView(_DecideView):
    def post(self, request):
        with transaction.atomic():
            rows = self._locked_pending(request)
            for b in rows:
                # The balance excludes pending bad debt, so this is what is still owed on the invoice
                # right now - it may have been paid down by cash/bank since the bad debt was recorded.
                if b.amount > b.payment.balance:
                    raise ValidationError(
                        {"ids": f"{b.payment} now has only {b.payment.balance} outstanding - less than the {b.amount} bad debt."}
                    )
                b.status = BadDebt.Status.APPROVED
                b.decided_by = request.user
                b.decided_at = timezone.now()
                b.save(update_fields=["status", "decided_by", "decided_at", "updated_at"])
        return Response({"approved": len(rows)})


class BadDebtRejectView(_DecideView):
    def post(self, request):
        reason = str(request.data.get("reason") or "").strip()[:255]
        with transaction.atomic():
            rows = self._locked_pending(request)
            for b in rows:
                b.status = BadDebt.Status.REJECTED
                b.decided_by = request.user
                b.decided_at = timezone.now()
                b.decision_note = reason
                b.save(update_fields=["status", "decided_by", "decided_at", "decision_note", "updated_at"])
        return Response({"rejected": len(rows)})
