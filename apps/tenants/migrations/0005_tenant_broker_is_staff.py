from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenants", "0004_tenant_blacklist"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenant",
            name="broker_is_staff",
            field=models.BooleanField(
                default=False,
                help_text=(
                    "True when broker_name matches a staff member flagged as a broker "
                    "(accounts.User.is_broker), as opposed to an outside/free-text broker. "
                    "Set automatically by TenantWriteSerializer - do not set directly."
                ),
            ),
        ),
    ]
