import datetime
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import RolePermission, User
from apps.properties.models import Property, PropertyType
from apps.receivables.models import Payment, PaymentRecordEdit, PaymentTransaction
from apps.rooms.models import Room, RoomType
from apps.tenants.models import Tenant

D = datetime.date


class PaymentHistoryEditTests(TestCase):
    """Editing a paid row in the Payment History modal updates that invoice and its
    collections (so reports / reconciliation follow) and logs before/after."""

    @classmethod
    def setUpTestData(cls):
        ptype = PropertyType.objects.create(name="Hotel")
        cls.prop = Property.objects.create(name="ZEREDIA 1", property_type=ptype)
        rtype = RoomType.objects.create(name="Studio")
        room = Room.objects.create(property=cls.prop, number="G 06", room_type=rtype, rent=Decimal("6500"))
        cls.tenant = Tenant.objects.create(
            room=room, full_name="Murath", phone="0522056067", id_type="emirates_id",
            id_number="784", check_in=D(2026, 11, 1), agreed_rent=Decimal("6500"),
        )
        cls.paid = Payment.objects.create(
            tenant=cls.tenant, type="rent", amount=Decimal("5200"), due_date=D(2026, 11, 5), period_label="November 2026",
        )
        cls.tx = PaymentTransaction.objects.create(payment=cls.paid, amount=Decimal("5200"), method="cash", date=D(2026, 11, 4))
        cls.other = Payment.objects.create(
            tenant=cls.tenant, type="rent", amount=Decimal("6500"), due_date=D(2026, 12, 5), period_label="December 2026",
        )
        cls.admin = User.objects.create_user(username="admin", password="x", role="super_admin")
        cls.staff = User.objects.create_user(username="st", password="x", role="staff", property=cls.prop)

    def setUp(self):
        self.api = APIClient()
        self.api.force_authenticate(self.admin)
        self.url = f"/api/v1/receivables/payment-history/payments/{self.paid.id}/"

    def body(self, **over):
        b = {
            "period_label": "November 2026", "amount": "5200", "due_date": "2026-11-05",
            "transactions": [{"id": str(self.tx.id), "amount": "5200", "method": "cash", "date": "2026-11-04"}],
            "reason": "typo",
        }
        b.update(over)
        return b

    def ledger(self):
        key = str(self.tenant.profile_id) if self.tenant.profile_id else f"tenant-{self.tenant.id}"
        return self.api.get(f"/api/v1/receivables/payment-history/{key}/").json()

    def test_edit_writes_through_only_to_that_invoice(self):
        r = self.api.patch(self.url, self.body(amount="5000", transactions=[
            {"id": str(self.tx.id), "amount": "5000", "method": "bank", "date": "2026-11-03"}]), format="json")
        self.assertEqual(r.status_code, 200, r.content)

        self.paid.refresh_from_db(); self.tx.refresh_from_db(); self.other.refresh_from_db()
        self.assertEqual((self.paid.amount, self.tx.amount, self.tx.method), (Decimal("5000.00"), Decimal("5000.00"), "bank"))
        self.assertEqual(self.tx.date, D(2026, 11, 3))
        self.assertEqual(self.other.amount, Decimal("6500.00"))  # other invoice untouched
        self.assertEqual(PaymentRecordEdit.objects.count(), 1)

        pays = {p["id"]: p for p in self.ledger()["payments"]}
        edited, untouched = pays[str(self.paid.id)], pays[str(self.other.id)]
        self.assertTrue(edited["is_edited"])
        self.assertEqual(Decimal(str(edited["amount"])), Decimal("5000"))
        self.assertEqual(edited["transactions"][0]["method"], "bank")
        self.assertFalse(untouched["is_edited"])
        self.assertEqual(edited["edits"][0]["before"]["amount"], "5200.00")
        self.assertEqual(edited["edits"][0]["after"]["amount"], "5000.00")
        self.assertEqual(edited["edits"][0]["edited_by"], "admin")

    def test_cash_to_bank_goes_to_reconciliation_pending(self):
        old = timezone.now() - datetime.timedelta(days=20)
        PaymentTransaction.objects.filter(pk=self.tx.pk).update(created_at=old)
        self.api.patch(self.url, self.body(transactions=[
            {"id": str(self.tx.id), "amount": "5200", "method": "bank", "date": "2026-11-04"}]), format="json")
        self.tx.refresh_from_db()
        self.assertEqual((self.tx.method, self.tx.approval_status), ("bank", "pending"))

        today = datetime.date.today().isoformat()
        rec = self.api.get(f"/api/v1/receivables/reconciliation/?date_from={today}&date_to={today}&status=pending").json()
        self.assertEqual([r["id"] for r in rec["results"]], [str(self.tx.id)])

        # approving it brings it into the accounts as bank money
        self.api.post("/api/v1/receivables/reconciliation/approve/", {"items": [{"kind": "payment", "id": str(self.tx.id)}]}, format="json")
        self.tx.refresh_from_db()
        self.assertEqual(self.tx.approval_status, "approved")

    def test_bank_to_cash_leaves_reconciliation(self):
        PaymentTransaction.objects.filter(pk=self.tx.pk).update(method="bank")
        self.api.patch(self.url, self.body(transactions=[
            {"id": str(self.tx.id), "amount": "5200", "method": "cash", "date": "2026-11-04"}]), format="json")
        self.tx.refresh_from_db()
        self.assertEqual((self.tx.method, self.tx.approval_status), ("cash", "approved"))

    def test_second_edit_appends_history(self):
        self.api.patch(self.url, self.body(amount="5100"), format="json")
        self.api.patch(self.url, self.body(amount="5000"), format="json")
        self.assertEqual(PaymentRecordEdit.objects.filter(payment=self.paid).count(), 2)
        line = {p["id"]: p for p in self.ledger()["payments"]}[str(self.paid.id)]
        self.assertEqual(len(line["edits"]), 2)
        self.assertEqual(line["edits"][1]["before"]["amount"], "5200.00")  # oldest = original values

    def test_no_change_rejected(self):
        self.assertEqual(self.api.patch(self.url, self.body(), format="json").status_code, 400)

    def test_unpaid_row_cannot_be_edited(self):
        url = f"/api/v1/receivables/payment-history/payments/{self.other.id}/"
        self.assertEqual(self.api.patch(url, self.body(amount="1"), format="json").status_code, 400)

    def test_foreign_transaction_rejected(self):
        r = self.api.patch(self.url, self.body(transactions=[
            {"id": "00000000-0000-0000-0000-000000000001", "amount": "1", "method": "cash", "date": "2026-11-04"}]), format="json")
        self.assertEqual(r.status_code, 400)

    def test_bad_values_rejected(self):
        self.assertEqual(self.api.patch(self.url, self.body(amount="0"), format="json").status_code, 400)
        self.assertEqual(self.api.patch(self.url, self.body(period_label="  "), format="json").status_code, 400)

    def test_staff_needs_permission(self):
        self.api.force_authenticate(self.staff)
        self.assertEqual(self.api.patch(self.url, self.body(amount="5000"), format="json").status_code, 403)
        RolePermission.objects.create(role="staff", code="payment_history.edit")
        self.staff = User.objects.get(pk=self.staff.pk)  # drop per-request permission cache
        self.api.force_authenticate(self.staff)
        self.assertEqual(self.api.patch(self.url, self.body(amount="5000"), format="json").status_code, 200)
