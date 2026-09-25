from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tenants", "0003_tenant_profile"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenantprofile",
            name="is_blacklisted",
            field=models.BooleanField(
                default=False,
                help_text="Blocks this person from having any new booking created against their phone number.",
            ),
        ),
        migrations.AddField(
            model_name="tenantprofile",
            name="blacklisted_reason",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="tenantprofile",
            name="blacklisted_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
