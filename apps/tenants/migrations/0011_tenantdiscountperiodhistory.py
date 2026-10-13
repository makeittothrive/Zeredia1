import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("tenants", "0010_tenantroomshift_rent_and_discounts"),
    ]

    operations = [
        migrations.CreateModel(
            name="TenantDiscountPeriodHistory",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("from_month", models.DateField()),
                ("to_month", models.DateField()),
                ("discounted_rent", models.DecimalField(decimal_places=2, max_digits=10)),
                ("note", models.CharField(blank=True, max_length=255)),
                (
                    "original_created_at",
                    models.DateTimeField(blank=True, help_text="When this discount row was first saved.", null=True),
                ),
                ("replaced_at", models.DateTimeField(auto_now_add=True)),
                (
                    "replaced_by",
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
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="discount_history",
                        to="tenants.tenant",
                    ),
                ),
            ],
            options={
                "db_table": "tenants_discount_period_history",
                "ordering": ["-replaced_at", "from_month"],
            },
        ),
    ]
