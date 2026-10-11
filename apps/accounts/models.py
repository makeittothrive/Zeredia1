from django.contrib.auth.models import AbstractUser
from django.core.exceptions import ValidationError
from django.db import models

from .managers import UserManager

# Captured before the class body below, because that class defines a field
# literally named `property` (FK to a Property) which would otherwise shadow
# the builtin `property` decorator for the rest of the class.
_builtin_property = property


class User(AbstractUser):
    """
    Extends Django's built-in user with the two roles the frontend expects:

    - super_admin: sees every property, every financial figure.
    - staff: scoped to exactly one property (`property` FK below); the
      frontend hides financial fields entirely for this role.
    """

    class Roles(models.TextChoices):
        SUPER_ADMIN = "super_admin", "Super Administrator"
        STAFF = "staff", "Staff"

    role = models.CharField(max_length=20, choices=Roles.choices, default=Roles.STAFF)
    property = models.ForeignKey(
        "properties.Property",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="staff_members",
        help_text="Required for staff users; must be blank for super admins.",
    )
    phone = models.CharField(max_length=32, blank=True)

    objects = UserManager()

    class Meta:
        db_table = "accounts_user"
        ordering = ["username"]

    def clean(self):
        super().clean()
        if self.role == self.Roles.STAFF and self.property_id is None:
            raise ValidationError({"property": "Staff users must be assigned a property."})
        if self.role == self.Roles.SUPER_ADMIN and self.property_id is not None:
            raise ValidationError({"property": "Super admins must not be tied to a single property."})

    def _is_super_admin(self):
        return self.role == self.Roles.SUPER_ADMIN

    is_super_admin = _builtin_property(_is_super_admin)

    def __str__(self):
        return f"{self.username} ({self.get_role_display()})"


class RolePermission(models.Model):
    """
    One granted permission code for a designation (User.role).

    Permissions are per designation, not per user: every staff user shares the
    rows with role="staff". Super admins are never stored here (they always
    have everything). Codes are defined in apps.common.rbac.CATALOG.
    """

    role = models.CharField(max_length=20, choices=User.Roles.choices)
    code = models.CharField(max_length=64)

    class Meta:
        db_table = "accounts_role_permission"
        ordering = ["role", "code"]
        constraints = [
            models.UniqueConstraint(fields=["role", "code"], name="uniq_role_permission"),
        ]

    def __str__(self):
        return f"{self.role}: {self.code}"
