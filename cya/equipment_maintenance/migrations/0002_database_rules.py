"""Composite keys, triggers and data-preserving reverse guard for equipment checklists."""

from django.db import migrations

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


def _composite_key(table, name, columns, target, target_columns):
    source = ",".join(f"`{column}`" for column in columns)
    destination = ",".join(f"`{column}`" for column in target_columns)
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY ({source}) "
        f"REFERENCES `{target}` ({destination}) ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


class Migration(migrations.Migration):
    dependencies = [("cya_equipment_maintenance", "0001_initial")]

    operations = [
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
