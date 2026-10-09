from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenants", "0007_tenant_rejected_status"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenant",
            name="first_month_rent",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text=(
                    "Optional override for the FIRST rent invoice of a monthly tenancy only. "
                    "NULL = auto-calculated from agreed rent (prorated / discounted as usual). "
                    "Every later month is unaffected and still uses agreed rent."
                ),
                max_digits=10,
                null=True,
            ),
        ),
    ]
