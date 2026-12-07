from django.db import migrations, models


class Migration(migrations.Migration):
    """Ações como support_asset_movement (22) e support_assets_legacy_import (28)
    passavam de 20 caracteres e o PostgreSQL recusava o registro (erro 500)."""

    dependencies = [
        ('flow', '0029_final_replay_manual_destination'),
    ]

    operations = [
        migrations.AlterField(
            model_name='auditlog',
            name='action',
            field=models.CharField(max_length=60),
        ),
    ]
