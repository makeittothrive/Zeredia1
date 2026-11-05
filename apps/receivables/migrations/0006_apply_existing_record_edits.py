from django.db import migrations
from django.utils import timezone


def apply_existing_edits(apps, schema_editor):
    """Edits saved before they wrote through were display-only. Apply the latest
    one per invoice to the real Payment / PaymentTransaction rows so they are
    not lost now that the ledger shows live values."""
    Payment = apps.get_model("receivables", "Payment")
    Tx = apps.get_model("receivables", "PaymentTransaction")
    Edit = apps.get_model("receivables", "PaymentRecordEdit")

    seen = set()
    for edit in Edit.objects.order_by("-created_at"):
        if edit.payment_id in seen:
            continue
        seen.add(edit.payment_id)
        after = edit.after or {}
        payment = Payment.objects.get(pk=edit.payment_id)
        for field in ("period_label", "amount", "due_date"):
            if field in after:
                setattr(payment, field, after[field])
        payment.save()
        for row in after.get("transactions", []):
            tx = Tx.objects.filter(pk=row["id"], payment_id=payment.pk).first()
            if tx is None:
                continue
            changed = (str(tx.amount), tx.method, tx.date.isoformat()) != (
                str(row["amount"]), row["method"], row["date"],
            )
            if not changed:
                continue
            tx.amount, tx.method, tx.date = row["amount"], row["method"], row["date"]
            if tx.method == "bank":
                tx.approval_status = "pending"
                tx.approved_by = None
                tx.approved_at = None
                tx.created_at = timezone.now()
            else:
                tx.approval_status = "approved"
                tx.transaction_number = ""
            tx.save()


class Migration(migrations.Migration):

    dependencies = [
        ("receivables", "0005_paymentrecordedit"),
    ]

    operations = [
        migrations.RunPython(apply_existing_edits, migrations.RunPython.noop),
    ]
