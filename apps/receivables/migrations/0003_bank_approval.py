import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ("receivables", "0002_payment_period_start"),
    ]

    operations = [
        migrations.AddField(
            model_name="paymenttransaction",
            name="transaction_number",
            field=models.CharField(blank=True, max_length=100, help_text="Bank reference / transaction number (optional, bank payments only)."),
        ),
        migrations.AddField(
            model_name="paymenttransaction",
            name="approval_status",
            field=models.CharField(choices=[("pending", "Pending"), ("approved", "Approved")], db_index=True, default="approved", max_length=10),
        ),
        migrations.AddField(
            model_name="paymenttransaction",
            name="approved_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="paymenttransaction",
            name="approved_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="customincome",
            name="transaction_number",
            field=models.CharField(blank=True, max_length=100, help_text="Bank reference / transaction number (optional, bank payments only)."),
        ),
        migrations.AddField(
            model_name="customincome",
            name="approval_status",
            field=models.CharField(choices=[("pending", "Pending"), ("approved", "Approved")], db_index=True, default="approved", max_length=10),
        ),
        migrations.AddField(
            model_name="customincome",
            name="approved_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="+", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="customincome",
            name="approved_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
