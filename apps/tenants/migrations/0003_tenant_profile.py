import uuid

import django.db.models.deletion
from django.db import migrations, models


def normalize_phone(raw):
    import re

    if not raw:
        return ""
    raw = raw.strip()
    plus = "+" if raw.startswith("+") else ""
    return plus + re.sub(r"\D", "", raw)


def backfill_profiles(apps, schema_editor):
    """
    Groups every existing Tenant row by normalized phone number and
    creates one TenantProfile per group, using the most recently created
    tenancy in each group as the source of the profile's display fields
    (name/email/id). Tenants with no phone on file each get their own
    profile (nothing to match them to).
    """
    Tenant = apps.get_model("tenants", "Tenant")
    TenantProfile = apps.get_model("tenants", "TenantProfile")

    groups = {}
    for tenant in Tenant.objects.order_by("created_at"):
        key = normalize_phone(tenant.phone)
        groups.setdefault(key, []).append(tenant)

    for key, tenants in groups.items():
        if key:
            latest = max(tenants, key=lambda t: t.created_at)
            profile = TenantProfile.objects.create(
                id=uuid.uuid4(),
                full_name=latest.full_name,
                phone=latest.phone,
                phone_key=key,
                email=latest.email,
                id_type=latest.id_type,
                id_number=latest.id_number,
            )
            Tenant.objects.filter(pk__in=[t.pk for t in tenants]).update(profile=profile)
        else:
            # No phone on file - can't be matched to anyone, so each gets
            # its own profile (falls back to a per-tenant unique key).
            for t in tenants:
                profile = TenantProfile.objects.create(
                    id=uuid.uuid4(),
                    full_name=t.full_name,
                    phone=t.phone,
                    phone_key=f"__none__{t.pk}",
                    email=t.email,
                    id_type=t.id_type,
                    id_number=t.id_number,
                )
                t.profile = profile
                t.save(update_fields=["profile"])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ("tenants", "0002_alter_tenant_check_out"),
    ]

    operations = [
        migrations.CreateModel(
            name="TenantProfile",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("full_name", models.CharField(max_length=200)),
                ("phone", models.CharField(max_length=32)),
                ("phone_key", models.CharField(editable=False, max_length=32, unique=True)),
                ("email", models.EmailField(blank=True, max_length=254)),
                ("id_type", models.CharField(blank=True, max_length=20)),
                ("id_number", models.CharField(blank=True, max_length=64)),
            ],
            options={
                "db_table": "tenants_profile",
                "ordering": ["full_name"],
            },
        ),
        migrations.AddField(
            model_name="tenant",
            name="profile",
            field=models.ForeignKey(
                blank=True,
                help_text="The person this tenancy belongs to (matched/created by phone number).",
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="tenancies",
                to="tenants.tenantprofile",
            ),
        ),
        migrations.RunPython(backfill_profiles, noop_reverse),
    ]
