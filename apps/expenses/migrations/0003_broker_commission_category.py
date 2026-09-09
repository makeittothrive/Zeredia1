from django.db import migrations, models


def seed_broker_commission_category(apps, schema_editor):
    ExpenseCategory = apps.get_model("expenses", "ExpenseCategory")
    ExpenseCategory.objects.get_or_create(
        name="Broker Commission",
        defaults={
            "splits_across_properties": False,
            "is_advance_return": False,
            "is_broker_commission": True,
        },
    )


def unseed_broker_commission_category(apps, schema_editor):
    ExpenseCategory = apps.get_model("expenses", "ExpenseCategory")
    ExpenseCategory.objects.filter(name="Broker Commission").delete()


class Migration(migrations.Migration):

    dependencies = [
        ("expenses", "0002_seed_categories"),
    ]

    operations = [
        migrations.AddField(
            model_name="expensecategory",
            name="is_broker_commission",
            field=models.BooleanField(
                default=False,
                help_text="Marks this as the broker-commission category (e.g. 'Broker Commission') "
                "- entries here are created/kept in sync automatically from a BrokerPayment.",
            ),
        ),
        migrations.AddConstraint(
            model_name="expensecategory",
            constraint=models.CheckConstraint(
                check=~models.Q(splits_across_properties=True, is_broker_commission=True),
                name="expense_category_not_both_common_and_broker_commission",
            ),
        ),
        migrations.AddConstraint(
            model_name="expensecategory",
            constraint=models.CheckConstraint(
                check=~models.Q(is_advance_return=True, is_broker_commission=True),
                name="expense_category_not_both_advance_return_and_broker_commission",
            ),
        ),
        migrations.RunPython(seed_broker_commission_category, unseed_broker_commission_category),
    ]
