import uuid

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("receivables", "0004_baddebt"),
    ]

    operations = [
        migrations.CreateModel(
            name="PaymentRecordEdit",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "reason",
                    models.CharField(blank=True, help_text="Why the record was edited (optional).", max_length=255),
                ),
                ("before", models.JSONField(help_text="Values shown before this edit.")),
                ("after", models.JSONField(help_text="Values shown after this edit.")),
                (
                    "edited_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "payment",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="record_edits",
                        to="receivables.payment",
                    ),
                ),
            ],
            options={
                "verbose_name": "Payment Record Edit",
                "verbose_name_plural": "Payment Record Edits",
                "db_table": "receivables_payment_record_edit",
                "ordering": ["-created_at"],
            },
        ),
    ]
