"""Asset-owned equipment checklists and immutable published versions (issue #833)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

APPEND_ONLY_TABLES = (
    "equipment_checklist",
    "equipment_checklist_end",
    "equipment_checklist_item",
    "equipment_checklist_version",
    "equipment_checklist_version_publication",
    "equipment_checklist_version_item",
)
RECEIPT_COMMANDS = (
    ("equipment_checklist", "EQUIPMENT_CHECKLIST_PUBLISH"),
    ("equipment_checklist_open", "EQUIPMENT_CHECKLIST_PUBLISH"),
    ("equipment_checklist_end", "EQUIPMENT_CHECKLIST_END"),
    ("equipment_checklist_item", "EQUIPMENT_CHECKLIST_PUBLISH"),
    ("equipment_checklist_draft", "EQUIPMENT_CHECKLIST_DRAFT_SAVE"),
    ("equipment_checklist_version", "EQUIPMENT_CHECKLIST_PUBLISH"),
    ("equipment_checklist_version_publication", "EQUIPMENT_CHECKLIST_PUBLISH"),
)
INTERNAL_KEYS = (
    (
        "equipment_checklist_open",
        "eq_chk_open_parent_fk",
        ("organization_id", "checklist_id", "asset_id"),
        "equipment_checklist",
        ("organization_id", "id", "asset_id"),
    ),
    (
        "equipment_checklist_end",
        "eq_chk_end_parent_fk",
        ("organization_id", "checklist_id", "asset_id"),
        "equipment_checklist",
        ("organization_id", "id", "asset_id"),
    ),
    (
        "equipment_checklist_item",
        "eq_chk_item_parent_fk",
        ("organization_id", "checklist_id", "asset_id"),
        "equipment_checklist",
        ("organization_id", "id", "asset_id"),
    ),
    (
        "equipment_checklist_draft",
        "eq_chk_draft_parent_fk",
        ("organization_id", "checklist_id", "asset_id"),
        "equipment_checklist",
        ("organization_id", "id", "asset_id"),
    ),
    (
        "equipment_checklist_draft",
        "eq_chk_draft_source_fk",
        ("organization_id", "source_version_id", "checklist_id", "asset_id"),
        "equipment_checklist_version",
        ("organization_id", "id", "checklist_id", "asset_id"),
    ),
    (
        "equipment_checklist_version",
        "eq_chk_version_parent_fk",
        ("organization_id", "checklist_id", "asset_id"),
        "equipment_checklist",
        ("organization_id", "id", "asset_id"),
    ),
    (
        "equipment_checklist_version_publication",
        "eq_chk_pub_version_fk",
        ("organization_id", "version_id", "checklist_id", "asset_id"),
        "equipment_checklist_version",
        ("organization_id", "id", "checklist_id", "asset_id"),
    ),
    (
        "equipment_checklist_version_item",
        "eq_chk_vi_version_fk",
        ("organization_id", "version_id", "checklist_id", "asset_id"),
        "equipment_checklist_version",
        ("organization_id", "id", "checklist_id", "asset_id"),
    ),
    (
        "equipment_checklist_version_item",
        "eq_chk_vi_item_fk",
        ("organization_id", "item_id", "checklist_id", "asset_id"),
        "equipment_checklist_item",
        ("organization_id", "id", "checklist_id", "asset_id"),
    ),
    (
        "equipment_checklist_version_item",
        "eq_chk_vi_item_kind_fk",
        ("organization_id", "item_id", "kind"),
        "equipment_checklist_item",
        ("organization_id", "id", "kind"),
    ),
)


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    for model_name in (
        "EquipmentChecklist",
        "EquipmentChecklistOpen",
        "EquipmentChecklistEnd",
        "EquipmentChecklistItem",
        "EquipmentChecklistDraft",
        "EquipmentChecklistVersion",
        "EquipmentChecklistVersionPublication",
        "EquipmentChecklistVersionItem",
    ):
        model = apps.get_model("cya_equipment_maintenance", model_name)
        if model.objects.using(alias).exists():
            raise RuntimeError("cannot reverse equipment checklist tables while they contain data")


def _immutable_guards():
    return [
        (
            f"CREATE TRIGGER `cya_eq_{table.removeprefix('equipment_checklist_').replace('equipment_checklist', 'checklist')}_{suffix}` "
            f"BEFORE {event} ON `{table}` FOR EACH ROW "
            "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        )
        for table in APPEND_ONLY_TABLES
        for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
    ]


def _receipt_guard(table, command_type, suffix, event):
    name = f"cya_{table}_{suffix}"
    return f"""CREATE TRIGGER `{name}` BEFORE {event} ON `{table}` FOR EACH ROW
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM `command_receipt` r
    WHERE r.id=NEW.command_id
      AND r.organization_id=NEW.organization_id
      AND r.actor_user_id=NEW.actor_user_id
      AND r.recorded_at=NEW.recorded_at
      AND r.command_type='{command_type}'
      AND r.service_identity IS NULL AND r.job_key IS NULL
  ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'equipment checklist receipt attribution mismatch';
  END IF;
END"""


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


def _composite_key(table, name, columns, target, target_columns):
    source = ",".join(f"`{column}`" for column in columns)
    destination = ",".join(f"`{column}`" for column in target_columns)
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY ({source}) "
        f"REFERENCES `{target}` ({destination}) ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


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
        migrations.RunSQL(
            sql=[_composite_key(*key) for key in INTERNAL_KEYS],
            reverse_sql=[
                statement
                for table, name, _columns, _target, _target_columns in reversed(INTERNAL_KEYS)
                for statement in (
                    f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `{table}`",
                )
            ],
        ),
        migrations.RunSQL(
            sql=_immutable_guards(),
            reverse_sql=[
                f"DROP TRIGGER IF EXISTS `cya_eq_{table.removeprefix('equipment_checklist_').replace('equipment_checklist', 'checklist')}_{suffix}`"
                for table in reversed(APPEND_ONLY_TABLES)
                for suffix in ("bd", "bu")
            ],
        ),
        migrations.RunSQL(
            sql=(
                "CREATE TRIGGER `cya_eq_version_item_bi` BEFORE INSERT "
                "ON `equipment_checklist_version_item` FOR EACH ROW BEGIN "
                "IF EXISTS (SELECT 1 FROM `equipment_checklist_version_publication` p "
                "WHERE p.organization_id=NEW.organization_id AND p.version_id=NEW.version_id) "
                "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'published checklist version is frozen'; "
                "END IF; END",
                "CREATE TRIGGER `cya_eq_version_publication_items_bi` BEFORE INSERT "
                "ON `equipment_checklist_version_publication` FOR EACH ROW BEGIN "
                "IF NOT EXISTS (SELECT 1 FROM `equipment_checklist_version_item` i "
                "WHERE i.organization_id=NEW.organization_id AND i.version_id=NEW.version_id) "
                "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'checklist version needs an item'; "
                "END IF; END",
            ),
            reverse_sql=(
                "DROP TRIGGER IF EXISTS `cya_eq_version_publication_items_bi`",
                "DROP TRIGGER IF EXISTS `cya_eq_version_item_bi`",
            ),
        ),
        migrations.RunSQL(
            sql=[
                _receipt_guard(table, command_type, "bi", "INSERT")
                for table, command_type in RECEIPT_COMMANDS
            ]
            + [
                _receipt_guard(
                    "equipment_checklist_draft", "EQUIPMENT_CHECKLIST_DRAFT_SAVE", "bu", "UPDATE"
                )
            ],
            reverse_sql=[
                f"DROP TRIGGER IF EXISTS `cya_{table}_{suffix}`"
                for table, _command_type in reversed(RECEIPT_COMMANDS)
                for suffix in (("bu", "bi") if table == "equipment_checklist_draft" else ("bi",))
            ],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
