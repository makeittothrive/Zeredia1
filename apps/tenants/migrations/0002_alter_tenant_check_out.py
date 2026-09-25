from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenants", "0001_initial"),
    ]

    operations = [
        migrations.AlterField(
            model_name="tenant",
            name="check_out",
            field=models.DateField(
                blank=True,
                help_text="Optional. Not collected when a booking is created - added later via Edit. The rent invoice schedule is only generated once this is set.",
                null=True,
            ),
        ),
    ]
