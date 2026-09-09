import os

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.models import User


class Command(BaseCommand):
    help = (
        "Creates (or updates) the initial super_admin account from the "
        "BOOTSTRAP_SUPERADMIN_* environment variables. Safe to run more "
        "than once (idempotent)."
    )

    def handle(self, *args, **options):
        username = os.environ.get("BOOTSTRAP_SUPERADMIN_USERNAME")
        password = os.environ.get("BOOTSTRAP_SUPERADMIN_PASSWORD")
        email = os.environ.get("BOOTSTRAP_SUPERADMIN_EMAIL", "")

        if not username or not password:
            raise CommandError(
                "BOOTSTRAP_SUPERADMIN_USERNAME and BOOTSTRAP_SUPERADMIN_PASSWORD "
                "must be set in the environment (.env) to run this command."
            )

        user, created = User.objects.get_or_create(
            username=username,
            defaults={
                "email": email,
                "role": User.Roles.SUPER_ADMIN,
                "is_staff": True,
                "is_superuser": True,
            },
        )
        user.set_password(password)
        user.role = User.Roles.SUPER_ADMIN
        user.is_staff = True
        user.is_superuser = True
        user.property = None
        user.save()

        verb = "Created" if created else "Updated"
        self.stdout.write(self.style.SUCCESS(f"{verb} super admin '{username}'."))
