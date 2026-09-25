from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='user',
            name='is_broker',
            field=models.BooleanField(
                default=False,
                help_text="When set, this staff member's name is also offered as a broker option "
                "when checking in a tenant (Tenant.broker_name), alongside free-text broker names.",
            ),
        ),
    ]
