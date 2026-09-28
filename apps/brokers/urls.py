from django.urls import include, path
from rest_framework.routers import DefaultRouter

from .views import BrokerPaymentViewSet, BrokerSettingsView, BrokersSummaryView, BrokerViewSet

router = DefaultRouter()
router.register("payments", BrokerPaymentViewSet, basename="broker-payment")
router.register("brokers", BrokerViewSet, basename="broker")

urlpatterns = [
    path("summary/", BrokersSummaryView.as_view(), name="brokers-summary"),
    path("settings/", BrokerSettingsView.as_view(), name="brokers-settings"),
    path("", include(router.urls)),
]
