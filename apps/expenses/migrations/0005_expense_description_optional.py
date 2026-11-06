from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("expenses", "0004_bank_approval"),
    ]

    operations = [
        migrations.AlterField(
            model_name="expense",
            name="description",
            field=models.CharField(blank=True, max_length=255),
        ),
    ]