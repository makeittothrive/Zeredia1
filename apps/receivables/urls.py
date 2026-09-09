from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import (
    CustomIncomeCategoryViewSet,
    CustomIncomeViewSet,
    PaymentViewSet,
    ReceivablesSummaryView,
)

router = DefaultRouter()
router.register("payments", PaymentViewSet, basename="payment")
router.register("custom-income/categories", CustomIncomeCategoryViewSet, basename="custom-income-category")
router.register("custom-income", CustomIncomeViewSet, basename="custom-income")

urlpatterns = [
    path("summary/", ReceivablesSummaryView.as_view(), name="receivables-summary"),
    path("", include(router.urls)),
]
