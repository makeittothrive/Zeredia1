import uuid

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ("receivables", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="WhatsAppReminder",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("due_date", models.DateField(help_text="The payment's due date this reminder was for.")),
                (
                    "phone",
                    models.CharField(
                        help_text="Destination number used (international format, no '+').", max_length=32
                    ),
                ),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "Pending"),
                            ("sent", "Sent"),
                            ("failed", "Failed"),
                            ("skipped", "Skipped"),
                        ],
                        default="pending",
                        max_length=10,
                    ),
                ),
                ("attempts", models.PositiveSmallIntegerField(default=0)),
                ("sent_at", models.DateTimeField(blank=True, null=True)),
                ("provider_response", models.TextField(blank=True)),
                ("error", models.TextField(blank=True)),
                (
                    "payment",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="whatsapp_reminders",
                        to="receivables.payment",
                    ),
                ),
            ],
            options={
                "db_table": "notifications_whatsapp_reminder",
                "ordering": ["-created_at"],
            },
        ),
        migrations.AddConstraint(
            model_name="whatsappreminder",
            constraint=models.UniqueConstraint(
                fields=("payment", "due_date"), name="uniq_whatsapp_reminder_per_due_date"
            ),
        ),
    ]
