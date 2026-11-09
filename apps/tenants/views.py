import datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.common.money import round_money
from apps.common.permissions import IsSuperAdmin
from apps.common.rbac import can_see_tenant_financials

from .history import (
    HistoryPagination,
    TenantHistoryFilter,
    TenantHistorySerializer,
    TenantHistoryStaffSerializer,
    history_financial_extras,
    left_on_expression,
)
from . import shifts as room_shifts
from .models import Tenant, TenantProfile
from .serializers import (
    ROOM_OCCUPIED_MESSAGE,
    TenantProfileSearchSerializer,
    TenantSerializer,
    TenantStaffSerializer,
    TenantWriteSerializer,
    room_is_occupied_for,
)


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
    search_fields = ["full_name", "phone", "email", "broker__name"]
    ordering_fields = ["check_in", "check_out", "created_at"]

    def get_queryset(self):
        qs = Tenant.objects.select_related(
            "room", "room__room_type", "room__property", "room__property__group", "room__property__property_type",
            "profile",
        ).prefetch_related(
            "documents",
            "discount_periods",
            # Backs TenantProfileLiteSerializer.get_stay_count() so it
            # doesn't fire one extra query per tenant in a list response.
            "profile__tenancies",
            # Backs BaseTenantSerializer.get_outstanding() (the check-out
            # "OUTSTANDING BALANCE" warning, user guide s9) - prefetching
            # both hops means it reads transactions in Python instead of
            # firing a `.transactions.aggregate()` query per payment.
            "payments__transactions",
            "payments__bad_debts",
            # Backs BaseTenantSerializer.get_room_shifts() (Tenant Details).
            "room_shifts__from_room",
            "room_shifts__to_room__property",
            "room_shifts__shifted_by",
            # Backs TenantSerializer.get_advance_returned() (History / Tenants
            # "Advance Return" column) - one prefetch instead of a query per row.
            "expense_entries__category",
        )
        if self.action in ("list", "retrieve", "to_be_vacated"):
            # Apply any scheduled room shift whose date has arrived, so the
            # list (and room occupancy) is never stale. No-op when nothing is due.
            room_shifts.apply_due_shifts()
        if self.action in ("history", "history_detail"):
            # History page: past tenancies only, newest departure first.
            # `left_on` is annotated here so the list, its date filters and
            # the serializers all share one definition of "when they left".
            qs = (
                qs.filter(status=Tenant.Status.CHECKED_OUT)
                .annotate(left_on=left_on_expression())
                .order_by("-left_on", "-check_in", "-created_at")
            )
        # Rejected bookings stay in the database but are hidden everywhere
        # (Tenants, Bookings, Approvals, History).
        qs = qs.exclude(status=Tenant.Status.REJECTED)
        user = self.request.user
        if user.is_super_admin:
            return qs
        return qs.filter(room__property_id=user.property_id) if user.property_id else qs.none()

    def get_serializer_class(self):
        if self.action in ("history", "history_detail"):
            return TenantHistorySerializer if can_see_tenant_financials(self.request.user) else TenantHistoryStaffSerializer
        if self.action in ("list", "retrieve", "to_be_vacated"):
            return TenantSerializer if can_see_tenant_financials(self.request.user) else TenantStaffSerializer
        return TenantWriteSerializer

    def get_permissions(self):
        # check_out is available to Admin AND Staff for their own property
        # (user guide s9/s15) - it's deliberately left off this admin-only
        # list. get_queryset() already scopes staff to their own property's
        # tenants, and check_out()'s self.get_object() runs through that
        # same scoping, so a staff request against another property's
        # tenant 404s rather than needing a separate check here.
        if self.action in ("update", "partial_update", "destroy", "approve", "reject", "blacklist", "unblacklist"):
            return [IsAuthenticated(), IsSuperAdmin()]
        return [IsAuthenticated()]

    @action(detail=False, methods=["get"], url_path="search-profiles")
    def search_profiles(self, request):
        """
        Typeahead lookup for the booking form's "existing tenant" search
        (frontend AddTenantModal/EditTenantModal): matches TenantProfile
        by name or phone so a returning tenant can be selected and have
        their name/phone/email/ID autofilled instead of re-typed.
        ?q= is required and must be at least 2 characters; returns at
        most 10 matches, most-recently-updated first.
        """
        q = (request.query_params.get("q") or "").strip()
        if len(q) < 2:
            return Response([])
        qs = TenantProfile.objects.filter(Q(full_name__icontains=q) | Q(phone__icontains=q)).order_by(
            "-updated_at"
        )[:10]
        return Response(TenantProfileSearchSerializer(qs, many=True).data)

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

        from .billing import MONTHLY, apply_first_month_override, generate_rent_periods

        room_id = request.data.get("room")
        rent_term = MONTHLY
        if room_id:
            room = Room.objects.filter(pk=room_id).only("rent_term").first()
            if room:
                rent_term = room.rent_term

        check_in_raw = request.data.get("check_in")
        check_out_raw = request.data.get("check_out")
        agreed_rent_raw = request.data.get("agreed_rent")

        if not check_in_raw:
            raise ValidationError({"detail": "check_in is required."})

        try:
            check_in = datetime.date.fromisoformat(str(check_in_raw))
            check_out = datetime.date.fromisoformat(str(check_out_raw)) if check_out_raw else None
        except ValueError:
            raise ValidationError({"detail": "check_in/check_out must be 'YYYY-MM-DD' dates."})

        if check_out and check_out < check_in:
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

        # Optional override for the first month's invoice only (monthly rooms).
        first_month_override = None
        first_month_raw = request.data.get("first_month_rent")
        if first_month_raw not in (None, ""):
            try:
                first_month_override = Decimal(str(first_month_raw))
            except (InvalidOperation, TypeError):
                raise ValidationError({"detail": "first_month_rent must be a valid number."})
            if first_month_override < 0:
                raise ValidationError({"detail": "first_month_rent cannot be negative."})

        # The auto-calculated first month (agreed rent, prorated for a
        # mid-month check-in, discount schedule applied) - always returned for
        # monthly rooms, even with no check-out date, so the booking form can
        # show it and pre-fill the editable "First month rent" box.
        first_month = None
        if rent_term == MONTHLY:
            first_auto = generate_rent_periods(
                check_in, None, agreed_rent, discount_periods, rent_term=MONTHLY, bill_through=check_in
            )
            if first_auto:
                fp = first_auto[0]
                first_month = {
                    "period_start": fp.period_start.isoformat(),
                    "period_end": fp.period_end.isoformat(),
                    "due_date": fp.due_date.isoformat(),
                    "auto_amount": fp.amount,
                    "amount": first_month_override if first_month_override is not None else fp.amount,
                    "is_override": first_month_override is not None,
                    "label": fp.label,
                    "discounted": fp.discounted,
                    "prorated": fp.prorated,
                }

        # No check-out date -> no full schedule here, but the first month is
        # still billed on approval (monthly rooms bill the current month up front).
        periods = apply_first_month_override(
            generate_rent_periods(check_in, check_out, agreed_rent, discount_periods, rent_term=rent_term),
            first_month_override,
            rent_term,
        )

        return Response(
            {
                "schedule_pending": check_out is None,
                "first_month": first_month,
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
        via billing.sync_rent_schedule() (user guide s8).

        Check-out is optional. If the booking has no check-out date yet, it
        is still approved, the advance invoice is still created, and the
        rent schedule is still generated - open-ended, billed up
        through today (see billing.sync_rent_schedule) instead of up
        through a check-out date. That schedule is kept caught up going
        forward by PaymentViewSet.get_queryset(), which re-syncs any
        active, open-ended tenant's schedule on every receivables read, so
        newly-elapsed months get billed automatically without needing a
        manual Edit.
        """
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

            # Same occupancy rule as booking creation, so two overlapping
            # pending bookings can't both be approved for one room.
            if room_is_occupied_for(tenant.room, tenant.check_in, exclude_pk=tenant.pk):
                raise ValidationError({"detail": ROOM_OCCUPIED_MESSAGE})

            tenant.status = Tenant.Status.ACTIVE
            tenant.save(update_fields=["status", "updated_at"])

            advance = round_money(tenant.advance_amount or 0)
            # Idempotent: a tenancy has at most one Advance invoice, so a
            # repeated/overlapping approve (double click, retry, slow
            # network) can never bill the advance twice.
            if advance > 0 and not tenant.payments.filter(type=Payment.Type.ADVANCE).exists():
                Payment.objects.create(
                    tenant=tenant,
                    type=Payment.Type.ADVANCE,
                    amount=advance,
                    due_date=tenant.check_in,
                    period_label="Advance Payment",
                )

            # Builds the *entire* rent schedule for the tenancy (not just a
            # single "First Period" invoice) - see billing.py. Runs
            # regardless of whether a check-out date is set - open-ended
            # tenancies are billed up through today instead.
            sync_rent_schedule(tenant)

        serializer = TenantSerializer(tenant, context=self.get_serializer_context())
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def reject(self, request, pk=None):
        """Rejects a pending booking: marks it status=rejected, which hides it from
        every tenant/booking list while keeping the row in the database. No
        payments exist yet for a pending tenant, so there's nothing else to unwind."""
        tenant = self.get_object()
        if tenant.status != Tenant.Status.PENDING_APPROVAL:
            raise ValidationError({"detail": "Only pending bookings can be rejected."})
        tenant.status = Tenant.Status.REJECTED
        tenant.save(update_fields=["status", "updated_at"])
        return Response({"id": str(tenant.pk), "status": tenant.status})

    @action(detail=True, methods=["post"], url_path="check-out")
    def check_out(self, request, pk=None):
        """Marks an active tenancy as checked out. Room.effective_status updates automatically.

        Refused (400) while the tenant has any unpaid RENT invoice (advance is ignored)."""
        tenant = self.get_object()
        if tenant.status != Tenant.Status.ACTIVE:
            raise ValidationError({"detail": "Only active tenancies can be checked out."})

        # Block check-out while any RENT invoice is unpaid (advance is exempt).
        # Same definition of "outstanding" the UI warning uses (see
        # BaseTenantSerializer.get_outstanding). Enforced here so it can't
        # be bypassed from the frontend.
        outstanding = self.get_serializer(tenant).data["outstanding"]
        if outstanding["count"] > 0:
            n = outstanding["count"]
            raise ValidationError(
                {
                    "detail": (
                        f"Cannot check out: {tenant.full_name} still owes AED {outstanding['balance']} "
                        f"across {n} unpaid rent invoice{'' if n == 1 else 's'}. "
                        "Clear the unpaid rent in Receivables first."
                    )
                }
            )

        tenant.status = Tenant.Status.CHECKED_OUT
        tenant.save(update_fields=["status", "updated_at"])
        serializer = self.get_serializer(tenant)
        return Response(serializer.data)

    @action(detail=True, methods=["post"])
    def blacklist(self, request, pk=None):
        """
        Blacklists the person behind this tenancy (their TenantProfile,
        matched across every stay by phone number - see TenantProfile),
        so no new booking can be created for their phone number going
        forward (TenantWriteSerializer.validate). Does NOT touch this or
        any other existing tenancy of theirs - an already-active stay is
        left to run its course; only future bookings are blocked.
        Optional body: {"reason": "..."}.
        """
        tenant = self.get_object()
        profile = tenant.profile
        if profile is None:
            raise ValidationError({"detail": "This tenant has no linked profile to blacklist."})

        reason = (request.data.get("reason") or "").strip()
        profile.is_blacklisted = True
        profile.blacklisted_reason = reason
        profile.blacklisted_at = timezone.now()
        profile.save(update_fields=["is_blacklisted", "blacklisted_reason", "blacklisted_at", "updated_at"])

        serializer = self.get_serializer(tenant)
        return Response(serializer.data)

    @action(detail=True, methods=["post"], url_path="unblacklist")
    def unblacklist(self, request, pk=None):
        """Reverses blacklist(): the person can be booked again."""
        tenant = self.get_object()
        profile = tenant.profile
        if profile is None:
            raise ValidationError({"detail": "This tenant has no linked profile."})

        profile.is_blacklisted = False
        profile.blacklisted_reason = ""
        profile.blacklisted_at = None
        profile.save(update_fields=["is_blacklisted", "blacklisted_reason", "blacklisted_at", "updated_at"])

        serializer = self.get_serializer(tenant)
        return Response(serializer.data)

    @action(detail=True, methods=["get"], url_path="shift-options")
    def shift_options(self, request, pk=None):
        """
        Rooms the tenant can be shifted to on `?date=YYYY-MM-DD`: same property,
        same rent term (the rent AMOUNT may differ), not under maintenance, and
        vacant on that date.
        Available to Admin and Staff (staff only reach their own property's
        tenants - get_object() runs through get_queryset()).
        """
        tenant = self.get_object()
        if tenant.status != Tenant.Status.ACTIVE:
            raise ValidationError({"detail": "Only active tenants can be shifted to another room."})
        try:
            shift_date = datetime.date.fromisoformat(request.query_params.get("date", ""))
        except ValueError:
            raise ValidationError({"detail": "A valid ?date=YYYY-MM-DD is required."})

        rooms = room_shifts.eligible_rooms(tenant, shift_date)
        return Response(
            {
                "date": shift_date.isoformat(),
                "results": [
                    {
                        "id": str(r.pk),
                        "number": r.number,
                        "floor": r.floor,
                        "room_type": r.room_type.name,
                        "rent": r.rent,
                        "rent_term": r.rent_term,
                    }
                    for r in rooms
                ],
            }
        )

    @action(detail=True, methods=["post"], url_path="shift-room")
    def shift_room(self, request, pk=None):
        """Body: {to_room, shift_date}. Shifts today/earlier happen now; future ones are scheduled."""
        from apps.rooms.models import Room

        tenant = self.get_object()
        to_room_id = request.data.get("to_room")
        if not to_room_id:
            raise ValidationError({"to_room": "Select the room to shift to."})
        try:
            shift_date = datetime.date.fromisoformat(str(request.data.get("shift_date", "")))
        except ValueError:
            raise ValidationError({"shift_date": "A valid shifting date is required."})
        try:
            to_room = Room.objects.get(pk=to_room_id)
        except (Room.DoesNotExist, ValueError, TypeError):
            raise ValidationError({"to_room": "Room not found."})

        room_shifts.create_shift(
            tenant, to_room, shift_date, user=request.user, discount_periods=request.data.get("discount_periods")
        )

        tenant = self.get_queryset().get(pk=tenant.pk)
        serializer_cls = TenantSerializer if can_see_tenant_financials(request.user) else TenantStaffSerializer
        return Response(serializer_cls(tenant, context=self.get_serializer_context()).data)

    @action(detail=True, methods=["post"], url_path="shift-preview")
    def shift_preview(self, request, pk=None):
        """
        Body: {to_room, shift_date, discount_periods?}. Read-only preview of the
        rent after the shift (same billing engine as the real schedule): the
        current vs new rent and the upcoming invoice amounts. Creates nothing.
        Admin and Staff (staff only reach their own property's tenants).
        """
        from apps.rooms.models import Room

        tenant = self.get_object()
        to_room_id = request.data.get("to_room")
        if not to_room_id:
            raise ValidationError({"to_room": "Select the room to shift to."})
        try:
            shift_date = datetime.date.fromisoformat(str(request.data.get("shift_date", "")))
        except ValueError:
            raise ValidationError({"shift_date": "A valid shifting date is required."})
        try:
            to_room = Room.objects.get(pk=to_room_id)
        except (Room.DoesNotExist, ValueError, TypeError):
            raise ValidationError({"to_room": "Room not found."})

        data = room_shifts.preview_shift(
            tenant, to_room, shift_date, discount_periods=request.data.get("discount_periods")
        )
        if not can_see_tenant_financials(request.user):
            # The tenant's current/agreed rent is a restricted figure for staff
            # (same rule as TenantStaffSerializer) - they only see what the new
            # room will charge.
            for key in ("current_rent", "difference"):
                data.pop(key, None)
            for period in data["periods"]:
                period.pop("old_amount", None)
        return Response(data)

    @action(detail=True, methods=["post"], url_path="cancel-shift")
    def cancel_shift(self, request, pk=None):
        """Cancels the tenant's pending (future-dated) room shift."""
        tenant = self.get_object()
        room_shifts.cancel_shift(tenant)
        tenant = self.get_queryset().get(pk=tenant.pk)
        serializer_cls = TenantSerializer if can_see_tenant_financials(request.user) else TenantStaffSerializer
        return Response(serializer_cls(tenant, context=self.get_serializer_context()).data)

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

        serializer_cls = TenantSerializer if can_see_tenant_financials(request.user) else TenantStaffSerializer
        serializer = serializer_cls(qs, many=True, context=self.get_serializer_context())
        return Response({"count": qs.count(), "results": serializer.data})

    @action(detail=False, methods=["get"])
    def history(self, request):
        """
        Every past (checked-out) tenancy - powers the frontend's "History"
        page. Paginated: {count, page, page_size, total_pages, results}.
        Filters: see history.TenantHistoryFilter. Staff only ever see their
        own property's tenancies (get_queryset) and the restricted fields.

        Rejected bookings are also stored as status=checked_out (see
        reject()), but they never had an invoice raised - invoices are
        created on approval - so requiring at least one Payment keeps them
        out of the history. (Edge case: an approved tenancy that ended
        before any invoice was raised is hidden too.)
        """
        from apps.receivables.models import Payment

        qs = self.get_queryset().filter(Exists(Payment.objects.filter(tenant=OuterRef("pk"))))

        filterset = TenantHistoryFilter(request.query_params, queryset=qs, request=request)
        if not filterset.is_valid():
            raise ValidationError({field: [str(e) for e in errs] for field, errs in filterset.errors.items()})

        paginator = HistoryPagination()
        page = paginator.paginate_queryset(filterset.qs, request, view=self)
        serializer = self.get_serializer(page, many=True)
        return paginator.get_paginated_response(serializer.data)

    @action(detail=True, methods=["get"], url_path="history-detail")
    def history_detail(self, request, pk=None):
        """
        Full record for the History modal: everything on the tenancy plus,
        for super_admin, the invoice/collection ledger, totals and broker
        commission. (Staff get the same restricted fields as elsewhere.)
        404s for tenancies that aren't checked out.
        """
        tenant = self.get_object()
        data = dict(self.get_serializer(tenant).data)
        if can_see_tenant_financials(request.user):
            data.update(history_financial_extras(tenant))
        return Response(data)