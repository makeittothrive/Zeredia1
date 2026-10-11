from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenants", "0009_tenantroomshift"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenantroomshift",
            name="new_rent",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                help_text=(
                    "Agreed rent from the shifting date onwards (the new room's listed rent). Rent periods that "
                    "START on/after shift_date are billed at this rate. NULL on shifts made before rent changes "
                    "were supported = billing unchanged."
                ),
                max_digits=10,
                null=True,
            ),
        ),
        migrations.AddField(
            model_name="tenantroomshift",
            name="discount_periods",
            field=models.JSONField(
                blank=True,
                default=list,
                help_text=(
                    "Discount schedule on the NEW rent: [{from_month: 'YYYY-MM-01', to_month: 'YYYY-MM-01', "
                    "discounted_rent: '1800', note: ''}]. Replaces the tenancy's own discount schedule for periods "
                    "starting on/after shift_date."
                ),
            ),
        ),
    ]
