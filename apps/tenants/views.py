import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.common.permissions import IsSuperAdmin

from .models import Tenant
from .serializers import TenantSerializer, TenantStaffSerializer, TenantWriteSerializer


class TenantViewSet(viewsets.ModelViewSet):
    """
    Serves both the frontend's "Tenants" and "Bookings" pages (Bookings is
    just this same list, ordered by check_in descending - pass
    `?ordering=-check_in`).

    - super_admin: full CRUD, full field visibility, can approve/reject/
      check_out.
    - staff: can list/retrieve (scoped to their own property, restricted
      fields - no ID/advance/agreed-rent/discount data) and can create new
      bookings for rooms in their own property (always land as
      pending_approval). Cannot update, delete, approve, reject, or check
      a tenant out.
    """

    filterset_fields = ["room", "room__property", "status", "id_type"]
    search_fields = ["full_name", "phone", "email", "broker_name"]
    ordering_fields = ["check_in", "check_out", "created_at"]

    def get_queryset(self):
        qs = Tenant.objects.select_related(
            "room", "room__property", "room__property__group", "room__property__property_type"
        ).prefetch_related(
            "documents",
            "discount_periods",
            # Backs BaseTenantSerializer.get_outstanding() (the check-out
            # "OUTSTANDING BALANCE" warning, user guide s9) - prefetching
            # both hops means it reads transactions in Python instead of
            # firing a `.transactions.aggregate()` query per payment.
            "payments__transactions",
        )
        user = self.request.user
        if user.is_super_admin:
            return qs
        return qs.filter(room__property_id=user.property_id) if user.property_id else qs.none()

    def get_serializer_class(self):
        if self.action in ("list", "retrieve", "to_be_vacated"):
            return TenantSerializer if self.request.user.is_super_admin else TenantStaffSerializer
        return TenantWriteSerializer

    def get_permissions(self):
        # check_out is available to Admin AND Staff for their own property
        # (user guide s9/s15) - it's deliberately left off this admin-only
        # list. get_queryset() already scopes staff to their own property's
        # tenants, and check_out()'s self.get_object() runs through that
        # same scoping, so a staff request against another property's
        # tenant 404s rather than needing a separate check here.
        if self.action in ("update", "partial_update", "destroy", "approve", "reject"):
            return [IsAuthenticated(), IsSuperAdmin()]
        return [IsAuthenticated()]

    @action(detail=False, methods=["post"], url_path="rent-plan-preview")
    def rent_plan_preview(self, request):
        """
        Stateless preview of the rent schedule a booking *would* generate,
        without creating anything - powers step 3 ("Confirm") of the
        Bookings flow (user guide s8: "On the review step you'll see a
        Rent plan preview showing exactly which invoices will be raised"
        and, for discounted bookings, "The booking review screen shows
        the discounted total before you approve"). Runs the exact same
        billing.generate_rent_periods() engine that approve() uses via
        sync_rent_schedule(), so what's shown here always matches what
        gets created on approval.

        Body: {"check_in": "YYYY-MM-DD", "check_out": "YYYY-MM-DD",
               "agreed_rent": 3000, "room": 12, "discount_periods": [{"from_month":
               "2026-08", "to_month": "2026-09", "discounted_rent": 2000}]}

        `room` should be the id of the room being booked - its
        `rent_term` (daily/weekly/monthly) decides the billing cycle
        used for the preview, exactly like sync_rent_schedule() does on
        approve(). If omitted, or the room can't be found, falls back to
        "monthly" (previous behaviour) so older frontend builds don't
        break.
        """
        from apps.rooms.models import Room

        from .billing import MONTHLY, generate_rent_periods

        room_id = request.data.get("room")
        rent_term = MONTHLY
        if room_id:
            room = Room.objects.filter(pk=room_id).only("rent_term").first()
            if room:
                rent_term = room.rent_term

        check_in_raw = request.data.get("check_in")
        check_out_raw = request.data.get("check_out")
        agreed_rent_raw = request.data.get("agreed_rent")

        if not check_in_raw or not check_out_raw:
            raise ValidationError({"detail": "check_in and check_out are both required."})

        try:
            check_in = datetime.date.fromisoformat(str(check_in_raw))
            check_out = datetime.date.fromisoformat(str(check_out_raw))
        except ValueError:
            raise ValidationError({"detail": "check_in/check_out must be 'YYYY-MM-DD' dates."})

        if check_out < check_in:
            raise ValidationError({"detail": "Check-out date must not be before check-in."})

        try:
            agreed_rent = Decimal(str(agreed_rent_raw))
        except (InvalidOperation, TypeError):
            raise ValidationError({"detail": "agreed_rent must be a valid number."})
        if agreed_rent <= 0:
            raise ValidationError({"detail": "agreed_rent must be greater than zero."})

        discount_periods = []
        for raw in request.data.get("discount_periods") or []:
            try:
                from_month = datetime.datetime.strptime(str(raw["from_month"]), "%Y-%m").date().replace(day=1)
                to_month = datetime.datetime.strptime(str(raw["to_month"]), "%Y-%m").date().replace(day=1)
                discounted_rent = Decimal(str(raw["discounted_rent"]))
            except (KeyError, ValueError, InvalidOperation, TypeError):
                raise ValidationError({"detail": "Each discount period needs from_month/to_month ('YYYY-MM') and a valid discounted_rent."})
            discount_periods.append(
                {"from_month": from_month, "to_month": to_month, "discounted_rent": discounted_rent}
            )

        periods = generate_rent_periods(check_in, check_out, agreed_rent, discount_periods, rent_term=rent_term)

        return Response(
            {
                "periods": [
                    {
                        "period_start": p.period_start.isoformat(),
                        "period_end": p.period_end.isoformat(),
                        "due_date": p.due_date.isoformat(),
                        "amount": p.amount,
                        "label": p.label,
                        "discounted": p.discounted,
                        "prorated": p.prorated,
                    }
                    for p in periods
                ],
                "total": sum((p.amount for p in periods), Decimal("0")),
            }
        )

    @action(detail=True, methods=["post"])
    def approve(self, request, pk=None):
        """Approves a pending booking, activates it, and generates the Advance
        invoice (if any) plus the full automated rent schedule - every month,
        prorated final period, correct due dates, discount schedule applied -
        via billing.sync_rent_schedule() (user guide s8)."""
        tenant = self.get_object()
        if tenant.status != Tenant.Status.PENDING_APPROVAL:
            raise ValidationError({"detail": "Only pending bookings can be approved."})

        # Local imports: apps.receivables depends on apps.tenants, so these
        # avoid a circular import at module load time.
        from apps.receivables.models import Payment

        from .billing import sync_rent_schedule

        with transaction.atomic():
            # Re-fetch under a row lock and re-check status inside the lock,
            # so two concurrent "approve" clicks can't both pass the initial
            # check above and both create a duplicate set of Payments.
            tenant = Tenant.objects.select_for_update().get(pk=tenant.pk)
            if tenant.status != Tenant.Status.PENDING_APPROVAL:
                raise ValidationError({"detail": "Only pending bookings can be approved."})

            tenant.status = Tenant.Status.ACTIVE
            tenant.save(update_fields=["status", "updated_at"])

            if tenant.advance_amount and tenant.advance_amount > 0:
                Payment.objects.create(
                    tenant=tenant,
                    type=Payment.Type.ADVANCE,
                    amount=tenant.advance_amount,
                    due_date=tenant.check_in,
                    period_label="Advance Payment",
                )

            # Builds the *entire* rent schedule for the tenancy (not just a
            # single "First Period" invoice) - see billing.py.
            sync_rent_schedule(tenant)

        serializer = TenantSerializer(tenant, context=self.get_serializer_context())
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        """Rejects a pending booking: archives it as checked out, same as a normal
        check-out, so the record (and the fact it was never approved) is kept for
        the audit trail instead of being deleted. No payments exist yet for a
        pending tenant, so there's nothing else to unwind."""
        tenant = self.get_object()
        if tenant.status != Tenant.Status.PENDING_APPROVAL:
            raise ValidationError({"detail": "Only pending bookings can be rejected."})
        tenant.status = Tenant.Status.CHECKED_OUT
        tenant.save(update_fields=["status", "updated_at"])
        serializer = self.get_serializer(tenant)
        return Response(serializer.data)

    @action(detail=True, methods=["post"], url_path="check-out")
    def check_out(self, request, pk=None):
        """Marks an active tenancy as checked out. Room.effective_status updates automatically."""
        tenant = self.get_object()
        if tenant.status != Tenant.Status.ACTIVE:
            raise ValidationError({"detail": "Only active tenancies can be checked out."})
        tenant.status = Tenant.Status.CHECKED_OUT
        tenant.save(update_fields=["status", "updated_at"])
        serializer = self.get_serializer(tenant)
        return Response(serializer.data)

    @action(detail=False, methods=["get"], url_path="to-be-vacated")
    def to_be_vacated(self, request):
        """
        Active tenancies checking out within `within_days` (default 30),
        soonest first - powers the frontend's "To Be Vacated" page.
        Optional `?property=<id>` filter (super_admin only; staff are
        already scoped to their own property).
        """
        try:
            within_days = int(request.query_params.get("within_days", 30))
        except ValueError:
            within_days = 30

        today = datetime.date.today()
        horizon = today + datetime.timedelta(days=within_days)

        qs = self.get_queryset().filter(
            status=Tenant.Status.ACTIVE, check_out__gte=today, check_out__lte=horizon
        ).order_by("check_out")

        property_id = request.query_params.get("property")
        if property_id and request.user.is_super_admin:
            qs = qs.filter(room__property_id=property_id)

        serializer_cls = TenantSerializer if request.user.is_super_admin else TenantStaffSerializer
        serializer = serializer_cls(qs, many=True, context=self.get_serializer_context())
        return Response({"count": qs.count(), "results": serializer.data})