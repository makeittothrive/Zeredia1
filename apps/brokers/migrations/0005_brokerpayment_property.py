import django.db.models.deletion
from django.db import migrations, models


def backfill_property_from_expense(apps, schema_editor):
    """
    Existing payments were all booked against the tenant's property, and that
    property is already stored on their mirrored Expense - copy it across so
    old rows show the same "paid from" property the books already reflect.
    """
    BrokerPayment = apps.get_model("brokers", "BrokerPayment")
    for bp in BrokerPayment.objects.filter(expense__isnull=False).select_related("expense"):
        if bp.expense.property_id:
            bp.property_id = bp.expense.property_id
            bp.save(update_fields=["property"])


class Migration(migrations.Migration):

    dependencies = [
        ("properties", "0001_initial"),
        ("brokers", "0004_broker_commission_tiers"),
    ]

    operations = [
        migrations.AddField(
            model_name="brokerpayment",
            name="property",
            field=models.ForeignKey(
                blank=True,
                help_text="The property whose books pay this commission (e.g. the head-office property). "
                "The mirrored 'Broker Commission' Expense is booked against it. Required when recording a "
                "new payment; only null on legacy rows recorded before this field existed, which fall back "
                "to the tenant's room's property.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="broker_payments",
                to="properties.property",
            ),
        ),
        migrations.RunPython(backfill_property_from_expense, migrations.RunPython.noop),
    ]
