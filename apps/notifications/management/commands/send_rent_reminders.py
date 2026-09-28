from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.notifications.aisensy import AiSensyClient
from apps.notifications.services import send_due_reminders


class Command(BaseCommand):
    help = (
        "Sends a WhatsApp (AiSensy) rent reminder to tenants whose payment is "
        "due in WHATSAPP_REMINDER_DAYS_BEFORE days (default 5). Idempotent - "
        "safe to run repeatedly; each payment is reminded once per due date."
    )

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="List who would be messaged; send nothing.")
        parser.add_argument("--days", type=int, default=None, help="Override days-before-due (default from settings).")
        parser.add_argument(
            "--scheduled",
            action="store_true",
            help="Scheduler mode: do nothing before WHATSAPP_REMINDER_SEND_HOUR (local time), "
            "so hourly runs only start sending at the chosen hour and retry failures afterwards.",
        )

    def handle(self, *args, **opts):
        dry_run = opts["dry_run"]

        if opts["scheduled"] and timezone.localtime().hour < settings.WHATSAPP_REMINDER_SEND_HOUR:
            self.stdout.write("Before the daily send hour - nothing to do yet.")
            return

        if not dry_run:
            if not settings.AISENSY_ENABLED:
                self.stdout.write(self.style.WARNING("AISENSY_ENABLED is false - skipping (use --dry-run to preview)."))
                return
            if not AiSensyClient().is_configured():
                raise CommandError("AISENSY_API_URL / AISENSY_API_KEY / AISENSY_CAMPAIGN_NAME must be set.")

        summary = send_due_reminders(days_before=opts["days"], dry_run=dry_run)

        self.stdout.write(f"Payments due on {summary.target_date}: {summary.candidates}")
        if dry_run:
            for row in summary.would_send:
                self.stdout.write(f"  would send -> {row['tenant']} ({row['phone']}) {row['params']}")
            self.stdout.write(self.style.SUCCESS(f"Dry run complete. {len(summary.would_send)} reminder(s) would be sent."))
            return

        self.stdout.write(
            self.style.SUCCESS(
                f"sent={summary.sent} failed={summary.failed} already_paid={summary.already_paid} "
                f"invalid_phone={summary.invalid_phone} already_sent={summary.already_sent} "
                f"retries_exhausted={summary.retries_exhausted}"
            )
        )
