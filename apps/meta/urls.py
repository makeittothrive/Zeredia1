from django.urls import path

from .views import MetaView

urlpatterns = [
    path("", MetaView.as_view(), name="meta"),
]
