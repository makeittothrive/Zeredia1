import re
import uuid

from django.db import migrations, models


def _id_key(raw):
    return re.sub(r"[^0-9A-Za-z]", "", raw or "").upper()


def split_profiles_by_phone_and_id(apps, schema_editor):
    """
    Profiles used to be keyed by phone alone, so different people sharing a
    number were merged. Re-group every tenancy by (phone_key, id_key): the
    first group keeps the existing profile, every other group gets a new one.
    """
    Tenant = apps.get_model("tenants", "Tenant")
    TenantProfile = apps.get_model("tenants", "TenantProfile")

    for profile in TenantProfile.objects.all():
        tenants = list(Tenant.objects.filter(profile=profile).order_by("created_at"))
        groups = {}
        for t in tenants:
            groups.setdefault(_id_key(t.id_number), []).append(t)

        if not groups:
            profile.id_key = _id_key(profile.id_number)
            profile.save(update_fields=["id_key"])
            continue

        own_key = _id_key(profile.id_number)
        keep = own_key if own_key in groups else next(iter(groups))
        profile.id_key = keep
        profile.save(update_fields=["id_key"])

        for key, members in groups.items():
            if key == keep:
                continue
            latest = members[-1]
            new = TenantProfile.objects.create(
                id=uuid.uuid4(),
                full_name=latest.full_name,
                phone=latest.phone,
                phone_key=profile.phone_key,
                id_key=key,
                email=latest.email,
                id_type=latest.id_type,
                id_number=latest.id_number,
                is_blacklisted=profile.is_blacklisted,
                blacklisted_reason=profile.blacklisted_reason,
                blacklisted_at=profile.blacklisted_at,
            )
            Tenant.objects.filter(pk__in=[m.pk for m in members]).update(profile=new)


class Migration(migrations.Migration):

    dependencies = [
        ("tenants", "0011_tenantdiscountperiodhistory"),
    ]

    operations = [
        migrations.AlterField(
            model_name="tenantprofile",
            name="phone_key",
            field=models.CharField(db_index=True, editable=False, max_length=40),
        ),
        migrations.AddField(
            model_name="tenantprofile",
            name="id_key",
            field=models.CharField(blank=True, default="", editable=False, max_length=64),
        ),
        migrations.RunPython(split_profiles_by_phone_and_id, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="tenantprofile",
            constraint=models.UniqueConstraint(fields=("phone_key", "id_key"), name="uniq_profile_phone_id"),
        ),
    ]
