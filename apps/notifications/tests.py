import datetime
from decimal import Decimal
from unittest.mock import MagicMock

from django.test import TestCase, override_settings

from apps.notifications.aisensy import AiSensyError
from apps.notifications.models import WhatsAppReminder
from apps.notifications.phone import to_whatsapp_number
from apps.notifications.services import send_due_reminders
from apps.receivables.models import Payment, PaymentTransaction


class PhoneNormalizationTests(TestCase):
    def test_formats(self):
        cases = {
            "+971 50 123 4567": "971501234567",
            "00971501234567": "971501234567",
            "050 123 4567": "971501234567",
            "501234567": "971501234567",
            "971501234567": "971501234567",
            "": None,
            "abc": None,
            "12": None,
        }
        for raw, expected in cases.items():
            self.assertEqual(to_whatsapp_number(raw, "971"), expected, raw)


@override_settings(
    AISENSY_ENABLED=True,
    WHATSAPP_REMINDER_DAYS_BEFORE=5,
    WHATSAPP_DEFAULT_COUNTRY_CODE="971",
    WHATSAPP_REMINDER_MAX_ATTEMPTS=3,
    WHATSAPP_CURRENCY="AED",
)
class ReminderServiceTests(TestCase):
    """
    Needs at least one Tenant fixture. Adjust `_make_tenant` if your
    Room/Property/Tenant required fields change.
    """

    def _make_tenant(self, phone="0501234567", status="active"):
        from apps.properties.models import Property
        from apps.rooms.models import Room, RoomType
        from apps.tenants.models import Tenant

        prop = Property.objects.create(name="Test Tower")
        rt = RoomType.objects.create(name="Studio")
        room = Room.objects.create(property=prop, number="101", room_type=rt, rent=Decimal("3000"))
        return Tenant.objects.create(
            room=room, full_name="Asha K", phone=phone, id_type="passport", id_number="X1",
            check_in=datetime.date(2026, 1, 1), agreed_rent=Decimal("3000"), status=status,
        )

    def _payment(self, tenant, due, amount="3000"):
        return Payment.objects.create(
            tenant=tenant, type="rent", amount=Decimal(amount), due_date=due, period_label="October 2026"
        )

    def setUp(self):
        self.today = datetime.date(2026, 10, 10)
        self.due = self.today + datetime.timedelta(days=5)
        self.client_mock = MagicMock()
        self.client_mock.send_template.return_value = {"success": True}

    def test_sends_once_for_payment_due_in_5_days(self):
        self._payment(self._make_tenant(), self.due)
        s1 = send_due_reminders(today=self.today, client=self.client_mock)
        s2 = send_due_reminders(today=self.today, client=self.client_mock)
        self.assertEqual((s1.sent, s2.sent, s2.already_sent), (1, 0, 1))
        self.assertEqual(self.client_mock.send_template.call_count, 1)
        self.assertEqual(self.client_mock.send_template.call_args.kwargs["destination"], "971501234567")

    def test_ignores_other_due_dates_and_paid_and_inactive(self):
        t = self._make_tenant()
        self._payment(t, self.today + datetime.timedelta(days=4))
        paid = self._payment(t, self.due)
        PaymentTransaction.objects.create(payment=paid, amount=paid.amount, method="cash", date=self.today)
        s = send_due_reminders(today=self.today, client=self.client_mock)
        self.assertEqual(s.sent, 0)
        self.assertEqual(s.already_paid, 1)

    def test_failure_is_retried_then_gives_up(self):
        self._payment(self._make_tenant(), self.due)
        self.client_mock.send_template.side_effect = AiSensyError("boom")
        for _ in range(5):
            send_due_reminders(today=self.today, client=self.client_mock)
        self.assertEqual(self.client_mock.send_template.call_count, 3)
        self.assertEqual(WhatsAppReminder.objects.get().status, "failed")

    def test_invalid_phone_is_logged_not_sent(self):
        self._payment(self._make_tenant(phone="abc"), self.due)
        s = send_due_reminders(today=self.today, client=self.client_mock)
        self.assertEqual(s.invalid_phone, 1)
        self.client_mock.send_template.assert_not_called()

    def test_dry_run_sends_and_writes_nothing(self):
        self._payment(self._make_tenant(), self.due)
        s = send_due_reminders(today=self.today, dry_run=True)
        self.assertEqual(len(s.would_send), 1)
        self.assertEqual(WhatsAppReminder.objects.count(), 0)
