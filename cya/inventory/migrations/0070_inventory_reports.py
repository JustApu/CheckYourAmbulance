import django.db.models.deletion
import django.utils.timezone
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_inventory", "0069_inventory_imports"),
    ]

    operations = [
        migrations.CreateModel(
            name="SavedFilter",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("name", models.CharField(max_length=120)),
                ("report_kind", models.CharField(max_length=40)),
                ("definition", models.JSONField(default=dict)),
                ("shared_roles", models.JSONField(default=list)),
                ("active", models.BooleanField(default=True)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("revision", models.PositiveIntegerField(default=1)),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "owner",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
            ],
            options={
                "db_table": "saved_filter",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="saved_filter_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "owner", "name"),
                        name="saved_filter_owner_name",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(name__regex=r"\S"),
                        name="saved_filter_named",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(report_kind__regex=r"\S"),
                        name="saved_filter_report_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(revision__gte=1),
                        name="saved_filter_revision",
                    ),
                ],
            },
        ),
    ]
