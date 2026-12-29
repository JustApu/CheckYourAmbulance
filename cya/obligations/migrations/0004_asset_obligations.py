"""An obligation is of a vehicle's item or of an asset's item: columns and rules (SPEC EQC-9, #838).

What reads the asset, its checklist or its schedule is in cya_module_links 0012: those tables belong
to other modules. MariaDB does not check a composite key that has a NULL, so the selection of an
asset has keys of its own to its obligation and to the selection before it.
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields
from cya.core.role_widening import replace_trigger

RULES = importlib.import_module("cya.obligations.migrations.0002_database_rules")
ID_TYPE = "char(36) CHARACTER SET ascii COLLATE ascii_bin"
TABLES = {"obligation": "obligation", "obligationselection": "obligation_selection"}
# AlterField would write the column without the check that belongs to its type, also when undone.
_LATE = (
    "ALTER TABLE `obligation` MODIFY `late_seconds` integer UNSIGNED {} CHECK (`late_seconds` >= 0)"
)
KEYS = (
    ("cya_obl_previous_asset_fk", "previous_selection_id", "obligation_selection"),
    ("cya_obl_selected_asset_fk", "selected_obligation_id", "obligation"),
)
ANCHOR = "`asset_id`,`asset_item_id`,`due_at`"
RECONCILE = "'ASSET_OBLIGATIONS_RECONCILE'"


def _changed(name, *places):
    text = RULES.TRIGGERS[name]
    for old, new, times in places:
        if text.count(old) != times:
            raise RuntimeError(f"{name}: expected {times} of {old!r}")
        text = text.replace(old, new)
    return text


CHANGED = {
    "cya_obligation_bi": _changed(
        "cya_obligation_bi",
        (
            "r.command_type = IF(NEW.routine,",
            f"r.command_type = IF(NEW.asset_id IS NOT NULL, {RECONCILE}, IF(NEW.routine,",
            1,
        ),
        ("'AD_HOC_INSPECTION_REQUEST'))", "'AD_HOC_INSPECTION_REQUEST')))", 1),
        (
            "IF NOT EXISTS (SELECT 1 FROM requirement_version v",
            "IF NEW.asset_id IS NULL AND NOT EXISTS (SELECT 1 FROM requirement_version v",
            1,
        ),
    ),
    # An asset's obligation that was replaced or retired may apply again: its schedule or its
    # checklist can return to what it was, and the row of that content exists already.
    "cya_obligation_selection_bi": _changed(
        "cya_obligation_selection_bi",
        (
            "(r.command_type = 'OBLIGATIONS_RECONCILE'\n OR (",
            f"(r.command_type = IF(NEW.asset_id IS NULL, 'OBLIGATIONS_RECONCILE', {RECONCILE})\n"
            " OR (NEW.asset_id IS NULL AND ",
            1,
        ),
        (
            "AND s.vehicle_id=NEW.vehicle_id\n  AND s.item_id=NEW.item_id AND s.kit_key",
            "AND s.vehicle_id<=>NEW.vehicle_id\n  AND s.asset_id<=>NEW.asset_id"
            " AND s.asset_item_id<=>NEW.asset_item_id\n  AND s.item_id<=>NEW.item_id AND s.kit_key",
            1,
        ),
        ("AND d.vehicle_id=NEW.vehicle_id", "AND d.vehicle_id<=>NEW.vehicle_id", 1),
        (
            "IF NEW.selected_obligation_id IS NOT NULL THEN\n",
            "IF NEW.asset_id IS NOT NULL THEN\n"
            " IF NEW.selected_obligation_id IS NOT NULL"
            " AND NEW.selected_obligation_id<=>prior_selected\n"
            " THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'obligation already selected'; END IF;\n"
            "ELSEIF NEW.selected_obligation_id IS NOT NULL THEN\n",
            1,
        ),
    ),
}


def _nullable(model, name, target):
    """AlterField would write the column without its collation, which its keys need."""
    column = f"`{TABLES[model]}` MODIFY `{name}_id` {ID_TYPE}"
    return migrations.RunSQL(
        sql=f"ALTER TABLE {column} NULL",
        reverse_sql=f"ALTER TABLE {column} NOT NULL",
        state_operations=[
            migrations.AlterField(
                model_name=model,
                name=name,
                field=models.ForeignKey(
                    null=True,
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name="+",
                    to=target,
                ),
            )
        ],
    )


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse the undo, before it drops anything, while an obligation is about an asset."""
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT EXISTS (SELECT 1 FROM `obligation` WHERE `asset_id` IS NOT NULL)")
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_obligations while an obligation is about an asset (issue #838)"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_conditions", "0002_database_rules"),
        ("cya_core", "0006_maintenance_expiry_scopes"),
        ("cya_obligations", "0003_vehicle_officer_roles"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="obligation",
            name="obligation_window_order",
        ),
        migrations.AddField(
            model_name="obligation",
            name="asset_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="obligation",
            name="asset_item_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="obligation",
            name="asset_item_version_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="obligation",
            name="check_schedule_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="obligation",
            name="next_opens_at",
            field=models.DateTimeField(null=True),
        ),
        migrations.AddField(
            model_name="obligationselection",
            name="asset_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        migrations.AddField(
            model_name="obligationselection",
            name="asset_item_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True
            ),
        ),
        _nullable("obligation", "item", "cya_checklists.item"),
        migrations.RunSQL(
            sql=_LATE.format("NULL"),
            reverse_sql=_LATE.format("NOT NULL"),
            state_operations=[
                migrations.AlterField(
                    model_name="obligation",
                    name="late_seconds",
                    field=models.PositiveIntegerField(null=True),
                )
            ],
        ),
        _nullable("obligation", "requirement_version", "cya_obligations.requirementversion"),
        _nullable("obligation", "vehicle", "cya_checklists.vehicle"),
        _nullable("obligationselection", "item", "cya_checklists.item"),
        _nullable("obligationselection", "vehicle", "cya_checklists.vehicle"),
        migrations.AddIndex(
            model_name="obligation",
            index=models.Index(
                fields=["organization", "asset_id", "due_at"], name="obligation_asset_due"
            ),
        ),
        migrations.AddIndex(
            model_name="obligationselection",
            index=models.Index(
                fields=["organization", "asset_id", "due_at"], name="selection_asset_due"
            ),
        ),
        migrations.AddConstraint(
            model_name="obligation",
            constraint=models.UniqueConstraint(
                fields=(
                    "organization",
                    "asset_id",
                    "asset_item_id",
                    "due_at",
                    "asset_item_version_id",
                    "check_schedule_id",
                ),
                name="obligation_asset_natural_key",
            ),
        ),
        migrations.AddConstraint(
            model_name="obligation",
            constraint=models.UniqueConstraint(
                fields=("id", "asset_id", "asset_item_id", "due_at"), name="obligation_asset_anchor"
            ),
        ),
        migrations.AddConstraint(
            model_name="obligation",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("asset_id__isnull", True),
                        ("asset_item_id__isnull", True),
                        ("asset_item_version_id__isnull", True),
                        ("check_schedule_id__isnull", True),
                        ("item__isnull", False),
                        ("late_seconds__isnull", False),
                        ("next_opens_at__isnull", True),
                        ("requirement_version__isnull", False),
                        ("vehicle__isnull", False),
                    ),
                    models.Q(
                        ("asset_id__isnull", False),
                        ("asset_item_id__isnull", False),
                        ("asset_item_version_id__isnull", False),
                        ("check_schedule_id__isnull", False),
                        ("item__isnull", True),
                        ("kit_instance__isnull", True),
                        ("kit_key", "00000000-0000-0000-0000-000000000000"),
                        ("late_seconds__isnull", True),
                        ("requirement_version__isnull", True),
                        ("routine", True),
                        ("vehicle__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="obligation_one_subject",
            ),
        ),
        migrations.AddConstraint(
            model_name="obligation",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("early_at__lte", models.F("due_at")),
                    models.Q(
                        models.Q(("asset_id__isnull", True), ("due_at__lte", models.F("grace_at"))),
                        models.Q(("asset_id__isnull", False), ("next_opens_at__isnull", True)),
                        models.Q(
                            ("asset_id__isnull", False), ("grace_at__lt", models.F("next_opens_at"))
                        ),
                        _connector="OR",
                    ),
                ),
                name="obligation_window_order",
            ),
        ),
        migrations.AddConstraint(
            model_name="obligationselection",
            constraint=models.UniqueConstraint(
                fields=("organization", "asset_id", "asset_item_id", "due_at", "sequence"),
                name="selection_asset_sequence",
            ),
        ),
        migrations.AddConstraint(
            model_name="obligationselection",
            constraint=models.UniqueConstraint(
                fields=("id", "asset_id", "asset_item_id", "due_at"), name="selection_asset_anchor"
            ),
        ),
        migrations.AddConstraint(
            model_name="obligationselection",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("asset_id__isnull", True),
                        ("asset_item_id__isnull", True),
                        ("item__isnull", False),
                        ("vehicle__isnull", False),
                    ),
                    models.Q(
                        ("asset_id__isnull", False),
                        ("asset_item_id__isnull", False),
                        ("item__isnull", True),
                        ("kit_instance__isnull", True),
                        ("kit_key", "00000000-0000-0000-0000-000000000000"),
                        ("vehicle__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="selection_one_subject",
            ),
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `obligation_selection` ADD CONSTRAINT `{name}` "
                f"FOREIGN KEY (`{column}`,{ANCHOR}) REFERENCES `{target}` (`id`,{ANCHOR}) "
                "ON DELETE RESTRICT ON UPDATE RESTRICT"
                for name, column, target in KEYS
            ],
            # MariaDB keeps the key's index; without the column it would hold the name.
            reverse_sql=[
                statement
                for name, _column, _target in reversed(KEYS)
                for statement in (
                    f"ALTER TABLE `obligation_selection` DROP FOREIGN KEY `{name}`",
                    f"DROP INDEX IF EXISTS `{name}` ON `obligation_selection`",
                )
            ],
        ),
        *(replace_trigger(name, RULES.TRIGGERS[name], text) for name, text in CHANGED.items()),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
