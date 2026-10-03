from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .payment_history import PaymentHistoryViewSet
from .reconciliation import ReconciliationApproveView, ReconciliationCancelView, ReconciliationView
from .views import (
    CustomIncomeCategoryViewSet,
    CustomIncomeViewSet,
    PaymentViewSet,
    ReceivablesSummaryView,
)

router = DefaultRouter()
router.register("payments", PaymentViewSet, basename="payment")
router.register("payment-history", PaymentHistoryViewSet, basename="payment-history")
router.register("custom-income/categories", CustomIncomeCategoryViewSet, basename="custom-income-category")
router.register("custom-income", CustomIncomeViewSet, basename="custom-income")

urlpatterns = [
    path("summary/", ReceivablesSummaryView.as_view(), name="receivables-summary"),
    path("reconciliation/", ReconciliationView.as_view(), name="reconciliation"),
    path("reconciliation/approve/", ReconciliationApproveView.as_view(), name="reconciliation-approve"),
    path("reconciliation/cancel/", ReconciliationCancelView.as_view(), name="reconciliation-cancel"),
    path("", include(router.urls)),
]
