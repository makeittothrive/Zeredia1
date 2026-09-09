import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("expenses", "0003_broker_commission_category"),
        ("brokers", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="brokerpayment",
            name="expense",
            field=models.OneToOneField(
                blank=True,
                help_text="The auto-created 'Broker Commission' Expense that mirrors this payment "
                "(see brokers.services.sync_commission_expense). CASCADE so deleting that Expense "
                "in the Expenses page also removes this payment, keeping the Brokers total and Net "
                "Income in agreement - matches the user guide's 'no separate delete on the Brokers "
                "page' behaviour.",
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="broker_payment",
                to="expenses.expense",
            ),
        ),
    ]
