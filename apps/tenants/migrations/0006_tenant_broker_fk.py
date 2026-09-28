import django.db.models.deletion
from django.db import migrations, models


def populate_brokers(apps, schema_editor):
    """
    One-time backfill: creates a Broker row for every broker identity that
    was previously only implied by free text, then points each Tenant at
    the matching row.

    - Every staff User currently flagged is_broker=True gets (or claims)
      a Broker row with is_staff=True, linked via `user` - same identity
      rule the old code used to match staff brokers by display name
      (tenants.serializers._resolve_broker_is_staff).
    - Every distinct non-blank Tenant.broker_name still gets a Broker row
      (reusing the staff one above when the name matches), and every
      Tenant carrying that name is pointed at it via the new FK.
    """
    Tenant = apps.get_model("tenants", "Tenant")
    Broker = apps.get_model("brokers", "Broker")
    User = apps.get_model("accounts", "User")

    def get_or_create(name):
        name = (name or "").strip()
        if not name:
            return None
        broker = Broker.objects.filter(name__iexact=name).first()
        if broker is None:
            broker = Broker.objects.create(name=name)
        return broker

    # Safety net: if the column is already gone from the historical state
    # (e.g. an odd migration order), there are no flagged staff to backfill.
    has_is_broker = any(f.name == "is_broker" for f in User._meta.get_fields())
    flagged_users = User.objects.filter(is_broker=True) if has_is_broker else []

    for user in flagged_users:
        # Historical models only carry frozen fields, not the real
        # get_full_name() method, so it's re-derived here the same way
        # AbstractUser.get_full_name() does.
        display_name = f"{user.first_name} {user.last_name}".strip() or user.username
        display_name = display_name.strip()
        if not display_name:
            continue
        broker = get_or_create(display_name)
        if broker is None:
            continue
        if not broker.is_staff or broker.user_id != user.id:
            broker.is_staff = True
            broker.user_id = user.id
            broker.save()

    for tenant in Tenant.objects.exclude(broker_name="").only("id", "broker_name"):
        broker = get_or_create(tenant.broker_name)
        if broker is not None:
            Tenant.objects.filter(pk=tenant.pk).update(broker=broker)


def noop_reverse(apps, schema_editor):
    # Data is reconstructible from the Broker table if ever needed, but
    # there's nothing to do to reverse this step itself - RemoveField's
    # own reverse (re-adding broker_name/broker_is_staff as blank/False)
    # already runs after this in reverse order.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0002_user_is_broker"),
        ("brokers", "0003_broker"),
        ("tenants", "0005_tenant_broker_is_staff"),
    ]

    operations = [
        migrations.AddField(
            model_name="tenant",
            name="broker",
            field=models.ForeignKey(
                blank=True,
                help_text="Resolved from the broker name typed on this booking - see "
                "Broker.get_or_create_by_name(), called from TenantWriteSerializer.",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tenancies",
                to="brokers.broker",
            ),
        ),
        migrations.RunPython(populate_brokers, noop_reverse),
        migrations.RemoveField(
            model_name="tenant",
            name="broker_is_staff",
        ),
        migrations.RemoveField(
            model_name="tenant",
            name="broker_name",
        ),
    ]
