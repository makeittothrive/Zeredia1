from django.db import models

from apps.common.models import TimeStampedModel


class WhatsAppReminder(TimeStampedModel):
    """
    One row per (payment, due date) rent reminder sent over WhatsApp
    (via AiSensy). It doubles as:

    * the idempotency guard - the unique constraint means a payment is only
      ever reminded once for a given due date, no matter how many times the
      scheduler runs; and
    * the audit log - what number it went to, whether AiSensy accepted it,
      and the raw response/error, so failures can be debugged.

    `due_date` is a snapshot of Payment.due_date at reminder time, so if an
    admin later moves the due date the tenant is (correctly) reminded again
    for the new date.
    """

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"
        SKIPPED = "skipped", "Skipped"

    payment = models.ForeignKey(
        "receivables.Payment",
        on_delete=models.CASCADE,
        related_name="whatsapp_reminders",
    )
    due_date = models.DateField(help_text="The payment's due date this reminder was for.")
    phone = models.CharField(max_length=32, help_text="Destination number used (international format, no '+').")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    sent_at = models.DateTimeField(null=True, blank=True)
    provider_response = models.TextField(blank=True)
    error = models.TextField(blank=True)

    class Meta:
        db_table = "notifications_whatsapp_reminder"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["payment", "due_date"], name="uniq_whatsapp_reminder_per_due_date"),
        ]

    def __str__(self):
        return f"{self.payment} - {self.due_date} [{self.status}]"
