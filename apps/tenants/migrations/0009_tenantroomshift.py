import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("rooms", "0001_initial"),
        ("tenants", "0008_tenant_first_month_rent"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="TenantRoomShift",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("shift_date", models.DateField()),
                (
                    "status",
                    models.CharField(
                        choices=[("scheduled", "Scheduled"), ("completed", "Completed"), ("cancelled", "Cancelled")],
                        default="scheduled",
                        max_length=10,
                    ),
                ),
                ("from_listed_rent", models.DecimalField(decimal_places=2, max_digits=10)),
                ("to_listed_rent", models.DecimalField(decimal_places=2, max_digits=10)),
                ("completed_at", models.DateTimeField(blank=True, null=True)),
                ("cancelled_at", models.DateTimeField(blank=True, null=True)),
                (
                    "from_room",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, related_name="shifts_out", to="rooms.room"
                    ),
                ),
                (
                    "to_room",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, related_name="shifts_in", to="rooms.room"
                    ),
                ),
                (
                    "shifted_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE, related_name="room_shifts", to="tenants.tenant"
                    ),
                ),
            ],
            options={
                "db_table": "tenants_room_shift",
                "ordering": ["-shift_date", "-created_at"],
            },
        ),
        migrations.AddConstraint(
            model_name="tenantroomshift",
            constraint=models.UniqueConstraint(
                condition=models.Q(("status", "scheduled")),
                fields=("tenant",),
                name="one_scheduled_shift_per_tenant",
            ),
        ),
    ]
