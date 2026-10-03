from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("receivables", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="payment",
            name="period_start",
            field=models.DateField(
                blank=True,
                null=True,
                help_text="First day of the rent period this invoice covers (set by the billing engine; empty on older rows).",
            ),
        ),
    ]
