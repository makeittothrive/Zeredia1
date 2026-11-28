from django.urls import path

from .views import DashboardReceivablesView, DashboardSummaryView

urlpatterns = [
    path("summary/", DashboardSummaryView.as_view(), name="dashboard-summary"),
    path("receivables/", DashboardReceivablesView.as_view(), name="dashboard-receivables"),
]
