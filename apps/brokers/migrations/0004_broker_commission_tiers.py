from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("brokers", "0003_broker"),
    ]

    operations = [
        migrations.RemoveField(
            model_name="brokersettings",
            name="commission_rate",
        ),
        migrations.AddField(
            model_name="brokersettings",
            name="outside_broker_rate",
            field=models.DecimalField(
                decimal_places=4,
                default=Decimal("0.1000"),
                help_text="Stored as a fraction, e.g. 0.1000 = 10%. Applied to the tenant's first month "
                "rent (agreed_rent) when the referring broker is an outside broker (not staff).",
                max_digits=5,
            ),
        ),
        migrations.AddField(
            model_name="brokersettings",
            name="staff_long_stay_rate",
            field=models.DecimalField(
                decimal_places=4,
                default=Decimal("0.0750"),
                help_text="Stored as a fraction, e.g. 0.0750 = 7.5%. Applied to the tenant's first month "
                "rent when the referring broker is a staff broker and the tenant stays 3 months or more.",
                max_digits=5,
            ),
        ),
        migrations.AddField(
            model_name="brokersettings",
            name="staff_short_stay_rate",
            field=models.DecimalField(
                decimal_places=4,
                default=Decimal("0.0350"),
                help_text="Stored as a fraction, e.g. 0.0350 = 3.5%. Applied to the tenant's first month "
                "rent when the referring broker is a staff broker and the tenant stays less than 3 months.",
                max_digits=5,
            ),
        ),
    ]
