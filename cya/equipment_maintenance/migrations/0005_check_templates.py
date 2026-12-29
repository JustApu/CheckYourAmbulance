"""Checklist templates, and the schedule that a copied draft brings (SPEC §11.12 EQC-6, #835)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0006_maintenance_expiry_scopes"),
        ("cya_equipment_maintenance", "0004_check_schedule_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="EquipmentCheckTemplate",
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
                (
                    "template_key",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("revision", models.PositiveIntegerField()),
                ("name", models.CharField(max_length=200)),
                ("active", models.BooleanField()),
                ("items", models.JSONField()),
                ("schedule", models.JSONField(null=True)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "equipment_check_template",
            },
        ),
        migrations.AddField(
            model_name="equipmentchecklistdraft",
            name="schedule",
            field=models.JSONField(null=True),
        ),
        migrations.AddConstraint(
            model_name="equipmentchecklistdraft",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("schedule__isnull", True),
                    ("checklist_id__isnull", True),
                    _connector="OR",
                ),
                name="eq_chk_draft_schedule",
            ),
        ),
        migrations.AddField(
            model_name="equipmentchecktemplate",
            name="actor_user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="equipmentchecktemplate",
            name="command",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                to="cya_core.commandreceipt",
            ),
        ),
        migrations.AddField(
            model_name="equipmentchecktemplate",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddConstraint(
            model_name="equipmentchecktemplate",
            constraint=models.UniqueConstraint(
                fields=("organization", "template_key", "revision"),
                name="eq_tpl_revision",
            ),
        ),
        migrations.AddConstraint(
            model_name="equipmentchecktemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="eq_tpl_revision_pos"
            ),
        ),
        migrations.AddConstraint(
            model_name="equipmentchecktemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="eq_tpl_name"
            ),
        ),
    ]
