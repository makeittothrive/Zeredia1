from django.db.models.deletion import ProtectedError, RestrictedError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler


def custom_exception_handler(exc, context):
    """
    Wraps DRF's default handler so every error response has a consistent
    shape: {"detail": ..., "errors": {...}}. Keeps the frontend's error
    handling simple and uniform across all endpoints.

    Also converts Django's ProtectedError/RestrictedError (raised when
    deleting a row that other rows PROTECT/RESTRICT against - e.g.
    deleting a Tenant that has Payment history, or a Room that has
    Tenants) into a clean 400 instead of an unhandled 500, since DRF's
    default handler only understands APIException and a couple of other
    Django exceptions, not these.
    """
    if isinstance(exc, (ProtectedError, RestrictedError)):
        blocking_model = None
        protected_objects = getattr(exc, "protected_objects", None) or getattr(exc, "restricted_objects", None)
        if protected_objects:
            first = next(iter(protected_objects), None)
            if first is not None:
                blocking_model = first._meta.verbose_name

        detail = (
            f"Cannot delete this - it still has related {blocking_model or 'records'} referencing it. "
            "Remove or reassign those first."
        )
        return Response({"detail": detail, "errors": None}, status=status.HTTP_409_CONFLICT)

    response = drf_exception_handler(exc, context)

    if response is not None:
        errors = None
        detail = response.data

        if isinstance(response.data, dict):
            detail = response.data.get("detail", "Request failed.")
            errors = {k: v for k, v in response.data.items() if k != "detail"} or None

        response.data = {"detail": detail, "errors": errors}

    return response
