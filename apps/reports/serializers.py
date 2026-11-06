import datetime

from rest_framework import serializers

from apps.properties.models import Property


class ReportRangeQuerySerializer(serializers.Serializer):
    """
    Validates the query params for GET /api/v1/reports/range/.

    `from`/`to` are optional; a missing bound is open-ended (earliest /
    latest possible date), so omitting both returns all-time data, which is
    what the Reports page shows on first load. `property` is accepted from
    any caller but is only *honoured* for super_admin - see
    `validate()` - a staff user is always scoped to their own property
    regardless of what they pass, and passing someone else's property
    is rejected rather than silently ignored so a mistake in a client
    doesn't look like it succeeded.
    """

    property = serializers.PrimaryKeyRelatedField(
        queryset=Property.objects.all(), required=False, allow_null=True
    )

    def get_fields(self):
        # DRF matches incoming query params by a field's *name*, not its
        # `source` - so binding to the literal `?from=`/`?to=` params
        # requires fields actually named "from"/"to", which can't be
        # written as normal class attributes since `from` is a reserved
        # Python keyword. Injecting them here (as plain dict keys)
        # sidesteps that without renaming the public query params.
        fields = super().get_fields()
        fields["from"] = serializers.DateField(required=False)
        fields["to"] = serializers.DateField(required=False)
        return fields

    def validate(self, attrs):
        # A missing bound is open-ended, so no params at all = all-time data.
        date_from = attrs.get("from") or datetime.date.min
        date_to = attrs.get("to") or datetime.date.max

        if date_from > date_to:
            raise serializers.ValidationError({"from": "Must not be after 'to'."})

        request = self.context.get("request")
        user = getattr(request, "user", None)
        property_ = attrs.get("property")

        if user is not None and not user.is_super_admin:
            # Staff can't widen their own scope by passing another
            # property's id - force it back to their own, but reject
            # outright if they explicitly asked for a *different* one.
            if property_ is not None and property_.id != user.property_id:
                raise serializers.ValidationError(
                    {"property": "You may only request the report for your own property."}
                )
            property_ = Property.objects.filter(id=user.property_id).first() if user.property_id else None

        attrs["from"] = date_from
        attrs["to"] = date_to
        attrs["property"] = property_
        return attrs


class ReportMonthlyQuerySerializer(serializers.Serializer):
    """
    Validates the query params for GET /api/v1/reports/summary/.

    `months` is capped at 24 - this endpoint feeds a trend line chart,
    not a data export, so there's no legitimate reason for a caller to
    ask for more than two years in one response.
    """

    months = serializers.IntegerField(required=False, min_value=1, max_value=24, default=6)
    property = serializers.PrimaryKeyRelatedField(
        queryset=Property.objects.all(), required=False, allow_null=True
    )

    def validate(self, attrs):
        request = self.context.get("request")
        user = getattr(request, "user", None)
        property_ = attrs.get("property")

        if user is not None and not user.is_super_admin:
            if property_ is not None and property_.id != user.property_id:
                raise serializers.ValidationError(
                    {"property": "You may only request the report for your own property."}
                )
            property_ = Property.objects.filter(id=user.property_id).first() if user.property_id else None

        attrs["property"] = property_
        return attrs


# ---------------------------------------------------------------------------
# Output serializers - not bound to a model, but declared explicitly so the
# response shape is documented (drf-spectacular picks these up for the
# OpenAPI schema/Swagger docs) and so field types are enforced consistently
# rather than left to whatever a plain dict happens to contain.
# ---------------------------------------------------------------------------


class OccupancySerializer(serializers.Serializer):
    total_rooms = serializers.IntegerField()
    occupied = serializers.IntegerField()
    vacant = serializers.IntegerField()
    maintenance = serializers.IntegerField()
    occupancy_rate = serializers.FloatField()


class ReceivablesDueSerializer(serializers.Serializer):
    total = serializers.DecimalField(max_digits=12, decimal_places=2)
    collected = serializers.DecimalField(max_digits=12, decimal_places=2)
    balance = serializers.DecimalField(max_digits=12, decimal_places=2)


class PeriodFiguresSerializer(serializers.Serializer):
    cash_received = serializers.DecimalField(max_digits=12, decimal_places=2)
    bank_received = serializers.DecimalField(max_digits=12, decimal_places=2)
    total_income = serializers.DecimalField(max_digits=12, decimal_places=2)
    expenses = serializers.DecimalField(max_digits=12, decimal_places=2)
    net = serializers.DecimalField(max_digits=12, decimal_places=2)
    receivables_due = ReceivablesDueSerializer()


class PropertyBreakdownSerializer(serializers.Serializer):
    property_id = serializers.UUIDField()
    property_name = serializers.CharField()
    cash = serializers.DecimalField(max_digits=12, decimal_places=2)
    bank = serializers.DecimalField(max_digits=12, decimal_places=2)
    income = serializers.DecimalField(max_digits=12, decimal_places=2)
    expenses = serializers.DecimalField(max_digits=12, decimal_places=2)
    net = serializers.DecimalField(max_digits=12, decimal_places=2)


class NetIncomeByPropertySerializer(serializers.Serializer):
    property_id = serializers.UUIDField()
    property_name = serializers.CharField()
    income = serializers.DecimalField(max_digits=12, decimal_places=2)


class OverviewSerializer(serializers.Serializer):
    occupancy = OccupancySerializer()
    net_income = serializers.DecimalField(max_digits=12, decimal_places=2)
    advance_held = serializers.DecimalField(max_digits=12, decimal_places=2)
    advance_returns = serializers.DecimalField(max_digits=12, decimal_places=2)


class ReportRangeSerializer(serializers.Serializer):
    """Full response shape for GET /api/v1/reports/range/."""

    is_super_admin = serializers.BooleanField()
    range = serializers.DictField(child=serializers.DateField())
    overview = OverviewSerializer()
    period = PeriodFiguresSerializer()
    by_property = PropertyBreakdownSerializer(many=True)
    net_income_by_property = NetIncomeByPropertySerializer(many=True)


class MonthlyFigureSerializer(serializers.Serializer):
    """One point on the revenue-vs-expenses trend line. Keys match the
    frontend's `revD` chart data (`m`/`rev`/`exp`) exactly, plus a
    machine-sortable `month` for any consumer that needs it."""

    month = serializers.CharField()
    m = serializers.CharField()
    rev = serializers.DecimalField(max_digits=12, decimal_places=2)
    exp = serializers.DecimalField(max_digits=12, decimal_places=2)


class ReportMonthlySerializer(serializers.Serializer):
    """Full response shape for GET /api/v1/reports/summary/."""

    monthly = MonthlyFigureSerializer(many=True)