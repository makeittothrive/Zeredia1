from django.db import transaction
from rest_framework import generics, status, viewsets
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.views import TokenObtainPairView

from apps.common import rbac
from apps.common.permissions import IsSuperAdmin

from .models import RolePermission, User
from .serializers import UserSerializer, UserWriteSerializer, ZerediaTokenObtainPairSerializer


class LoginView(TokenObtainPairView):
    """POST {username, password} -> {access, refresh, user}."""

    serializer_class = ZerediaTokenObtainPairSerializer


class LogoutView(APIView):
    """POST {refresh} -> blacklists the refresh token so it can't be reused."""

    permission_classes = [IsAuthenticated]

    def post(self, request, *args, **kwargs):
        refresh_token = request.data.get("refresh")
        if not refresh_token:
            return Response({"detail": "Refresh token is required."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            token = RefreshToken(refresh_token)
            token.blacklist()
        except TokenError:
            return Response({"detail": "Token is invalid or already blacklisted."}, status=status.HTTP_400_BAD_REQUEST)
        return Response(status=status.HTTP_205_RESET_CONTENT)


class MeView(generics.RetrieveAPIView):
    """GET the currently authenticated user's profile."""

    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self):
        return self.request.user


class UserViewSet(viewsets.ModelViewSet):
    """
    Super-admin-only account management (create staff logins tied to a
    property, deactivate accounts, etc). Nothing here is seeded/hardcoded -
    accounts are created through this endpoint or the Django admin.
    """

    queryset = User.objects.select_related("property").all()
    permission_classes = [IsAuthenticated, IsSuperAdmin]
    filterset_fields = ["role", "property", "is_active"]
    search_fields = ["username", "email", "first_name", "last_name"]
    ordering_fields = ["username", "date_joined"]

    def get_serializer_class(self):
        if self.action in ("list", "retrieve"):
            return UserSerializer
        return UserWriteSerializer


class RolePermissionsView(APIView):
    """
    Super-admin-only. Permissions are per designation (role), not per user.

    GET  -> {"catalog": [...pages and actions...], "roles": {"staff": [codes]}}
    PUT  -> body {"role": "staff", "permissions": [codes]} replaces that
            designation's permission set. Super admin cannot be edited.
    """

    permission_classes = [IsAuthenticated, IsSuperAdmin]

    def _payload(self):
        return {
            "catalog": [
                {
                    "id": page["id"],
                    "label": page["label"],
                    "actions": [{"code": code, "label": label} for code, label in page["actions"]],
                }
                for page in rbac.CATALOG
            ],
            "roles": {
                User.Roles.STAFF: [c for c in rbac.ALL_CODES if c in rbac.role_codes(User.Roles.STAFF)],
            },
        }

    def get(self, request):
        return Response(self._payload())

    def put(self, request):
        role = request.data.get("role", User.Roles.STAFF)
        if role != User.Roles.STAFF:
            return Response(
                {"detail": "Only the Staff designation can be edited. Super admin always has full access."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        codes = request.data.get("permissions")
        if not isinstance(codes, list):
            return Response({"permissions": "A list of permission codes is required."}, status=status.HTTP_400_BAD_REQUEST)
        unknown = sorted({c for c in codes if c not in rbac.ALL_CODES})
        if unknown:
            return Response({"permissions": f"Unknown permission codes: {', '.join(map(str, unknown))}"},
                            status=status.HTTP_400_BAD_REQUEST)
        final = rbac.normalize(codes)
        with transaction.atomic():
            RolePermission.objects.filter(role=role).delete()
            RolePermission.objects.bulk_create([RolePermission(role=role, code=c) for c in final])
        return Response(self._payload())
