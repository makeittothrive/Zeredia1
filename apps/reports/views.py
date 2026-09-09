from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .serializers import (
    ReportMonthlyQuerySerializer,
    ReportMonthlySerializer,
    ReportRangeQuerySerializer,
    ReportRangeSerializer,
)
from .services import build_monthly_summary, build_range_report


class ReportRangeView(APIView):
    """
    GET /api/v1/reports/range/?from=YYYY-MM-DD&to=YYYY-MM-DD&property=<uuid>

    Backs the whole Reports.jsx page: occupancy, all-time net income,
    advance held/returned, the date-range income/expense panel
    (including the cash-vs-bank split and receivables due in that
    window), the per-property breakdown table, and the "Net Income by
    Property" chart data.

    Open to any authenticated user, not just super_admin - staff have
    their own (heavily reduced) Reports view in the frontend, scoped to
    their single property. All scoping is enforced server-side by
    ReportRangeQuerySerializer + build_range_report(), so a staff user
    can never pull figures for a property they aren't assigned to.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        query = ReportRangeQuerySerializer(data=request.query_params, context={"request": request})
        query.is_valid(raise_exception=True)
        validated = query.validated_data

        report = build_range_report(
            user=request.user,
            date_from=validated["from"],
            date_to=validated["to"],
            property_=validated.get("property"),
        )
        return Response(ReportRangeSerializer(report).data)


class ReportMonthlySummaryView(APIView):
    """
    GET /api/v1/reports/summary/?months=6&property=<uuid>

    Backs the month-over-month "Revenue vs Expenses" trend line -
    consumed by Dashboard.jsx directly, and is the endpoint Reports.jsx
    itself points at for its historical-chart placeholder panel.

    Same scoping rules as ReportRangeView: a staff user is always
    pinned to their own property regardless of the `property` param.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        query = ReportMonthlyQuerySerializer(data=request.query_params, context={"request": request})
        query.is_valid(raise_exception=True)
        validated = query.validated_data

        summary = build_monthly_summary(
            user=request.user,
            months=validated["months"],
            property_=validated.get("property"),
        )
        return Response(ReportMonthlySerializer(summary).data)
