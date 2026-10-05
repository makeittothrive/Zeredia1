from django.db import migrations, models


def mark_rejected(apps, schema_editor):
    """
    Until now a rejected booking was stored as status=checked_out. Those rows
    never had an invoice/payment raised (invoices are created on approval), so
    checked-out tenants with no Payment are re-labelled as rejected.
    """
    Tenant = apps.get_model("tenants", "Tenant")
    Payment = apps.get_model("receivables", "Payment")
    paid_ids = Payment.objects.values("tenant_id")
    Tenant.objects.filter(status="checked_out").exclude(pk__in=paid_ids).update(status="rejected")


class Migration(migrations.Migration):

    dependencies = [
        ("tenants", "0006_tenant_broker_fk"),
        ("receivables", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="tenant",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending_approval", "Pending Approval"),
                    ("active", "Active"),
                    ("checked_out", "Checked Out"),
                    ("rejected", "Rejected"),
                ],
                default="pending_approval",
                max_length=20,
            ),
        ),
        migrations.RunPython(mark_rejected, migrations.RunPython.noop),
    ]
