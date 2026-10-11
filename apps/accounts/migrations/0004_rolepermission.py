from django.db import migrations, models

# Snapshot of what staff could do before designation-based permissions
# existed, so nothing changes until the super admin edits the Staff row on
# the Permissions page. Kept inline on purpose (migrations must not depend on
# app code that may change later).
DEFAULT_STAFF_CODES = [
    "dashboard.view",
    "properties.view",
    "rooms.view", "rooms.edit",
    "tenants.view", "tenants.create", "tenants.checkout", "tenants.shift_room",
    "bookings.view", "bookings.create",
    "vacating.view",
    "history.view",
    "receivables.view", "receivables.record_payment", "receivables.create",
    "payment_history.view",
    "bad_debt.view",
    "expenses.view", "expenses.create",
    "reports.view",
]


def seed_staff_defaults(apps, schema_editor):
    RolePermission = apps.get_model("accounts", "RolePermission")
    for code in DEFAULT_STAFF_CODES:
        RolePermission.objects.get_or_create(role="staff", code=code)


class Migration(migrations.Migration):

    dependencies = [
        ("accounts", "0003_remove_user_is_broker"),
    ]

    operations = [
        migrations.CreateModel(
            name="RolePermission",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                (
                    "role",
                    models.CharField(
                        choices=[("super_admin", "Super Administrator"), ("staff", "Staff")],
                        max_length=20,
                    ),
                ),
                ("code", models.CharField(max_length=64)),
            ],
            options={
                "db_table": "accounts_role_permission",
                "ordering": ["role", "code"],
            },
        ),
        migrations.AddConstraint(
            model_name="rolepermission",
            constraint=models.UniqueConstraint(fields=("role", "code"), name="uniq_role_permission"),
        ),
        migrations.RunPython(seed_staff_defaults, migrations.RunPython.noop),
    ]
