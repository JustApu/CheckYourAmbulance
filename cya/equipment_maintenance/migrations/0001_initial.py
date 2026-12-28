"""Asset-owned equipment checklists and immutable published versions (issue #833)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


def _identity(*, primary_key=False, default=False, null=False):
    values = {
        "db_collation": "ascii_bin",
        "max_length": 36,
        "null": null,
    }
    if primary_key:
        values.update(primary_key=True, serialize=False)
    if default:
        values.update(default=cya.accounts.fields.new_id, editable=False)
    return cya.accounts.fields.IdentityIDField(**values)


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0006_maintenance_expiry_scopes"),
    ]

    operations = [
        migrations.CreateModel(
            name="EquipmentChecklist",
            fields=[
                ("id", _identity(primary_key=True, default=True)),
                ("asset_id", _identity()),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_checklist",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="eq_chk_org_id"),
                    models.UniqueConstraint(
                        fields=("organization", "id", "asset_id"),
                        name="eq_chk_org_id_asset",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="EquipmentChecklistOpen",
            fields=[
                ("checklist_id", _identity(primary_key=True)),
                ("asset_id", _identity()),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_checklist_open",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "asset_id"), name="eq_chk_open_org_asset"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "checklist_id", "asset_id"),
                        name="eq_chk_open_org_chk_asset",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="EquipmentChecklistEnd",
            fields=[
                ("checklist_id", _identity(primary_key=True)),
                ("asset_id", _identity()),
                ("reason", models.CharField(max_length=2000)),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_checklist_end",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "checklist_id", "asset_id"),
                        name="eq_chk_end_org_chk_asset",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason__regex", r"\S")),
                        name="eq_chk_end_reason",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="EquipmentChecklistItem",
            fields=[
                ("id", _identity(primary_key=True, default=True)),
                ("checklist_id", _identity()),
                ("asset_id", _identity()),
                ("kind", models.CharField(max_length=20)),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_checklist_item",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="eq_chk_item_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "id", "kind"),
                        name="eq_chk_item_identity_kind",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "id", "checklist_id", "asset_id"),
                        name="eq_chk_item_identity_pin",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("kind__in", ("condition", "count", "measurement", "expiration_date"))
                        ),
                        name="eq_chk_item_kind",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="EquipmentChecklistDraft",
            fields=[
                ("id", _identity(primary_key=True, default=True)),
                ("asset_id", _identity()),
                ("checklist_id", _identity(null=True)),
                ("source_version_id", _identity(null=True)),
                ("revision", models.PositiveIntegerField()),
                ("items", models.JSONField(default=list)),
                ("removed_item_ids", models.JSONField(default=list)),
                ("removed_draft_item_ids", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_checklist_draft",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "asset_id"), name="eq_chk_draft_org_asset"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="eq_chk_draft_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="eq_chk_draft_rev"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("checklist_id__isnull", True), ("source_version_id__isnull", True)
                            ),
                            models.Q(
                                ("checklist_id__isnull", False),
                                ("source_version_id__isnull", False),
                            ),
                            _connector="OR",
                        ),
                        name="eq_chk_draft_source",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="EquipmentChecklistVersion",
            fields=[
                ("id", _identity(primary_key=True, default=True)),
                ("checklist_id", _identity()),
                ("asset_id", _identity()),
                ("revision", models.PositiveIntegerField()),
                ("effective_at", models.DateTimeField()),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_checklist_version",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="eq_chk_ver_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "id", "checklist_id", "asset_id"),
                        name="eq_chk_ver_parent_pin",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "checklist_id", "revision"),
                        name="eq_chk_ver_rev",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "checklist_id", "effective_at"),
                        name="eq_chk_ver_effective",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="eq_chk_ver_rev_pos"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("effective_at__gte", models.F("recorded_at"))),
                        name="eq_chk_ver_effective_after_publish",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="EquipmentChecklistVersionPublication",
            fields=[
                ("version_id", _identity(primary_key=True)),
                ("checklist_id", _identity()),
                ("asset_id", _identity()),
                ("recorded_at", models.DateTimeField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_checklist_version_publication",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "version_id", "checklist_id", "asset_id"),
                        name="eq_chk_pub_version_pin",
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="EquipmentChecklistVersionItem",
            fields=[
                ("id", _identity(primary_key=True, default=True)),
                ("version_id", _identity()),
                ("checklist_id", _identity()),
                ("item_id", _identity()),
                ("asset_id", _identity()),
                ("position", models.PositiveIntegerField()),
                ("name", models.CharField(max_length=200)),
                ("instructions", models.CharField(blank=True, default="", max_length=2000)),
                ("kind", models.CharField(max_length=20)),
                ("expected_count", models.PositiveIntegerField(null=True)),
                ("count_unit", models.CharField(max_length=40, null=True)),
                ("measurement_unit", models.CharField(max_length=40, null=True)),
                (
                    "measurement_min",
                    models.DecimalField(decimal_places=3, max_digits=12, null=True),
                ),
                (
                    "measurement_max",
                    models.DecimalField(decimal_places=3, max_digits=12, null=True),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_checklist_version_item",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="eq_chk_vi_org_id"),
                    models.UniqueConstraint(
                        fields=("organization", "version_id", "item_id", "asset_id"),
                        name="eq_chk_vi_item_pin",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "version_id", "position"),
                        name="eq_chk_vi_position",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "id", "asset_id"), name="eq_chk_vi_asset_pin"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("kind__in", ("condition", "count", "measurement", "expiration_date"))
                        ),
                        name="eq_chk_vi_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("position__gte", 1)), name="eq_chk_vi_position_pos"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", r"\S")), name="eq_chk_vi_name"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("measurement_min__isnull", True))
                        | models.Q(("measurement_max__isnull", True))
                        | models.Q(("measurement_min__lte", models.F("measurement_max"))),
                        name="eq_chk_vi_measure_range",
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(
                                ("count_unit__isnull", True),
                                ("expected_count__isnull", True),
                                ("kind", "condition"),
                                ("measurement_max__isnull", True),
                                ("measurement_min__isnull", True),
                                ("measurement_unit__isnull", True),
                            )
                            | models.Q(
                                ("count_unit__isnull", False),
                                ("expected_count__isnull", False),
                                ("kind", "count"),
                                ("measurement_max__isnull", True),
                                ("measurement_min__isnull", True),
                                ("measurement_unit__isnull", True),
                            )
                            | models.Q(
                                ("count_unit__isnull", True),
                                ("expected_count__isnull", True),
                                ("kind", "measurement"),
                                ("measurement_unit__isnull", False),
                            )
                            | models.Q(
                                ("count_unit__isnull", True),
                                ("expected_count__isnull", True),
                                ("kind", "expiration_date"),
                                ("measurement_max__isnull", True),
                                ("measurement_min__isnull", True),
                                ("measurement_unit__isnull", True),
                            )
                        ),
                        name="eq_chk_vi_kind_fields",
                    ),
                ],
            },
        ),
    ]
