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
    is_broker = models.BooleanField(
        default=False,
        help_text="When set, this staff member's name is also offered as a broker option "
        "when checking in a tenant, alongside free-text broker names. Keeping this on "
        "creates/updates a matching row in brokers.Broker (see Broker.sync_staff_broker, "
        "wired up via accounts.signals on every User save).",
    )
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
