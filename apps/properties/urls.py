from rest_framework.routers import DefaultRouter

from .views import PropertyGroupViewSet, PropertyTypeViewSet, PropertyViewSet

router = DefaultRouter()
router.register("groups", PropertyGroupViewSet, basename="property-group")
router.register("types", PropertyTypeViewSet, basename="property-type")
router.register("", PropertyViewSet, basename="property")

urlpatterns = router.urls
