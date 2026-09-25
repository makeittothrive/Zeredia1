import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("brokers", "0002_brokerpayment_expense"),
    ]

    operations = [
        migrations.CreateModel(
            name="Broker",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("name", models.CharField(max_length=200, unique=True)),
                (
                    "is_staff",
                    models.BooleanField(
                        default=False,
                        help_text="True when this broker is also a staff member flagged as a broker "
                        "(accounts.User.is_broker), as opposed to an outside/free-text broker. "
                        "Kept in sync automatically from User.is_broker - do not set directly.",
                    ),
                ),
                (
                    "user",
                    models.OneToOneField(
                        blank=True,
                        help_text="Set when is_staff=True - the staff account this broker corresponds to. "
                        "Linked/unlinked automatically as that user's is_broker flag changes.",
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="broker_profile",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={
                "db_table": "brokers_broker",
                "ordering": ["name"],
            },
        ),
    ]
