import json
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.receivables.models import Payment
from apps.tenants.models import Tenant

from .aisensy import AiSensyClient, AiSensyError
from .models import WhatsAppReminder
from .phone import to_whatsapp_number

logger = logging.getLogger(__name__)


@dataclass
class ReminderSummary:
    target_date: object = None
    candidates: int = 0          # payments falling due on the target date (active tenants)
    already_paid: int = 0
    sent: int = 0
    failed: int = 0
    invalid_phone: int = 0
    already_sent: int = 0        # reminded earlier (idempotency)
    retries_exhausted: int = 0
    would_send: list = field(default_factory=list)  # populated in dry-run mode


# ---------------------------------------------------------------------------
# Message content
# ---------------------------------------------------------------------------
def build_template_params(payment):
    """
    Values for the AiSensy template placeholders, IN ORDER. This order must
    match the placeholders of the approved template, e.g.:

        Hello {{1}}, this is a reminder that your {{2}} payment of
        {{3}} is due on {{4}} for {{5}}. Please arrange payment on time.

    Change the list here (and only here) if the template wording changes.
    """
    tenant = payment.tenant
    room = tenant.room
    balance = Decimal(payment.balance)
    return [
        tenant.full_name,                                         # {{1}} tenant name
        payment.period_label,                                     # {{2}} e.g. "October 2026"
        f"{settings.WHATSAPP_CURRENCY} {balance:,.0f}",           # {{3}} outstanding amount
        payment.due_date.strftime("%d %b %Y"),                    # {{4}} e.g. "15 Oct 2026"
        f"{room.property.name}, Room {room.number}",              # {{5}} where
    ]


# ---------------------------------------------------------------------------
# Core job
# ---------------------------------------------------------------------------
def send_due_reminders(*, today=None, days_before=None, dry_run=False, client=None):
    """
    Finds every unpaid payment due exactly `days_before` days from `today`
    (default: WHATSAPP_REMINDER_DAYS_BEFORE = 5) for an ACTIVE tenant, and
    sends each tenant one WhatsApp reminder via AiSensy.

    Safe to run as often as you like: a (payment, due_date) pair that has
    already been reminded is skipped, and a failed send is retried on later
    runs up to WHATSAPP_REMINDER_MAX_ATTEMPTS times.

    With dry_run=True nothing is sent or written; the would-be recipients
    are returned in `summary.would_send`.
    """
    today = today or timezone.localdate()
    days_before = settings.WHATSAPP_REMINDER_DAYS_BEFORE if days_before is None else days_before
    target = today + timedelta(days=days_before)

    summary = ReminderSummary(target_date=target)
    if not dry_run:
        client = client or AiSensyClient()

    payments = (
        Payment.objects.filter(due_date=target, tenant__status=Tenant.Status.ACTIVE)
        .select_related("tenant", "tenant__room", "tenant__room__property")
    )

    for payment in payments:
        summary.candidates += 1

        if payment.computed_status == "paid":
            summary.already_paid += 1
            continue

        number = to_whatsapp_number(payment.tenant.phone, settings.WHATSAPP_DEFAULT_COUNTRY_CODE)

        if dry_run:
            if number is None:
                summary.invalid_phone += 1
            summary.would_send.append(
                {
                    "tenant": payment.tenant.full_name,
                    "phone": number or f"INVALID ({payment.tenant.phone!r})",
                    "params": build_template_params(payment),
                }
            )
            continue

        outcome = _send_one(payment, number, client)
        _tally(summary, outcome)

    return summary


def _send_one(payment, number, client):
    """Sends (or skips) a single reminder inside a row lock. Returns an outcome string."""
    with transaction.atomic():
        reminder, _ = WhatsAppReminder.objects.select_for_update().get_or_create(
            payment=payment,
            due_date=payment.due_date,
            defaults={"phone": number or payment.tenant.phone[:32]},
        )

        if reminder.status == WhatsAppReminder.Status.SENT:
            return "already_sent"
        if (
            reminder.status == WhatsAppReminder.Status.FAILED
            and reminder.attempts >= settings.WHATSAPP_REMINDER_MAX_ATTEMPTS
        ):
            return "retries_exhausted"

        if number is None:
            reminder.status = WhatsAppReminder.Status.SKIPPED
            reminder.error = f"Invalid or missing phone number: {payment.tenant.phone!r}"
            reminder.save(update_fields=["status", "error", "updated_at"])
            return "invalid_phone"

        reminder.phone = number
        reminder.attempts += 1
        try:
            response = client.send_template(
                destination=number,
                user_name=payment.tenant.full_name,
                template_params=build_template_params(payment),
            )
        except AiSensyError as exc:
            logger.warning("WhatsApp reminder failed for payment %s: %s", payment.pk, exc)
            reminder.status = WhatsAppReminder.Status.FAILED
            reminder.error = str(exc)
            reminder.save()
            return "failed"

        reminder.status = WhatsAppReminder.Status.SENT
        reminder.sent_at = timezone.now()
        reminder.error = ""
        reminder.provider_response = json.dumps(response)[:2000]
        reminder.save()
        return "sent"


def _tally(summary, outcome):
    field_name = {
        "sent": "sent",
        "failed": "failed",
        "invalid_phone": "invalid_phone",
        "already_sent": "already_sent",
        "retries_exhausted": "retries_exhausted",
    }[outcome]
    setattr(summary, field_name, getattr(summary, field_name) + 1)
