from django.urls import path

from .views import ReportMonthlySummaryView, ReportRangeView

urlpatterns = [
    path("range/", ReportRangeView.as_view(), name="reports-range"),
    path("summary/", ReportMonthlySummaryView.as_view(), name="reports-summary"),
]
