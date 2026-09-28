from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0002_user_is_broker'),
        # tenants.0006 reads User.is_broker to backfill Broker rows, so that
        # migration must run BEFORE this one drops the column. Without this
        # dependency, a fresh database could apply this first and 0006 crashes
        # with "Cannot resolve keyword 'is_broker'".
        ('tenants', '0006_tenant_broker_fk'),
    ]

    operations = [
        migrations.RemoveField(
            model_name='user',
            name='is_broker',
        ),
    ]
