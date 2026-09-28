from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import ExpenseCategoryViewSet, ExpenseSummaryView, ExpenseViewSet, PendingAdvanceReturnsView

router = DefaultRouter()
router.register("categories", ExpenseCategoryViewSet, basename="expense-category")
router.register("", ExpenseViewSet, basename="expense")

urlpatterns = [
    path("summary/", ExpenseSummaryView.as_view(), name="expense-summary"),
    path("pending-advance-returns/", PendingAdvanceReturnsView.as_view(), name="expense-pending-advance-returns"),
    path("", include(router.urls)),
]