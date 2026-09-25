from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import BrokerPaymentViewSet, BrokerSettingsView, BrokersSummaryView

router = DefaultRouter()
router.register("payments", BrokerPaymentViewSet, basename="broker-payment")

urlpatterns = [
    path("summary/", BrokersSummaryView.as_view(), name="brokers-summary"),
    path("settings/", BrokerSettingsView.as_view(), name="brokers-settings"),
    path("", include(router.urls)),
]
