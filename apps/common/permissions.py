"""
Role model (mirrors the frontend):

- super_admin: full access to every property, every room, all financials.
- staff: scoped to the single property assigned to their user account;
  read-only on financial-style fields is enforced at the serializer level
  in later modules (receivables/expenses) - for properties & rooms, staff
  can view their own property and its rooms, and update room status
  (e.g. flag maintenance) but cannot create/delete properties.
"""
from rest_framework import permissions


class IsSuperAdmin(permissions.BasePermission):
    """Allows access only to super_admin users."""

    message = "This action is restricted to super administrators."

    def has_permission(self, request, view):
        return bool(
            request.user
            and request.user.is_authenticated
            and request.user.role == request.user.Roles.SUPER_ADMIN
        )


class IsSuperAdminOrReadOnly(permissions.BasePermission):
    """Staff can read; only super_admin can write."""

    def has_permission(self, request, view):
        if not (request.user and request.user.is_authenticated):
            return False
        if request.method in permissions.SAFE_METHODS:
            return True
        return request.user.role == request.user.Roles.SUPER_ADMIN


class IsSuperAdminOrOwnPropertyStaff(permissions.BasePermission):
    """
    Used only on Room's dedicated status-update action: super_admin may
    touch any room; staff may only touch rooms in their own property.
    """

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated)

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.role == user.Roles.SUPER_ADMIN:
            return True
        return user.property_id is not None and user.property_id == obj.property_id


class ScopedToOwnProperty(permissions.BasePermission):
    """
    Object-level check: super_admin may touch anything; staff may only
    touch objects belonging to their assigned property.

    Most objects this guards (Payment, CustomIncome, Expense) expose a
    `property_id` that can legitimately be None (company-wide entries) -
    those are treated as visible-to-everyone, matching get_queryset()'s
    `Q(property_id=own) | Q(property__isnull=True)` filtering. Objects
    with no `property_id` attribute at all (e.g. Property itself) fall
    back to comparing the object's own id.
    """

    def has_object_permission(self, request, view, obj):
        user = request.user
        if user.is_super_admin:
            return True
        if user.property_id is None:
            return False

        if hasattr(obj, "property_id"):
            return obj.property_id is None or obj.property_id == user.property_id
        return obj.id == user.property_id
