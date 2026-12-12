"""The item_alias table: an item's alternate names (SPEC 15.4.0 §4.9 LOC-3; issue #203).

Append-only (A): an Administrator adds or removes a name with the audited ITEM_ALIAS_CHANGE
command (cya.checklists.aliases), and the names in force are those added and not since removed.
Besides the table, this adds the rules every audited append-only table has (0002_database_rules):
organization-pair foreign keys, the id and roles CHECKs, the append-only triggers and the receipt
attribution guard on insert. Uniqueness of a name ignoring case and accents, and the limit of ten,
are kept by the command under the organization row lock: MariaDB has no accent-folding
expression to index. Each row's `sequence` (1, 2, 3, ... per item, unique per item) is the order
the item's changes were made, for replay: two changes can share a recorded_at instant, and the id
is random.

Reversing drops the table, so it is refused while the table holds a row (the guard is the last
operation, so on reverse it runs first).
"""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

UUID = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
ROLES = '["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]'

# (constraint, statement)
FOREIGN_KEYS = [
    (
        f"cya_item_alias_{column}_org_fk",
        f"ALTER TABLE `item_alias` ADD CONSTRAINT `cya_item_alias_{column}_org_fk` "
        f"FOREIGN KEY (organization_id,{column}) REFERENCES `{table}` (organization_id,id) "
        "ON DELETE RESTRICT ON UPDATE RESTRICT",
    )
    for column, table in (
        ("actor_user_id", "user"),
        ("command_id", "command_receipt"),
        ("item_id", "item"),
    )
]

# (constraint, condition)
CHECKS = [
    ("cya_item_alias_uuid", f"cast(`id` as char charset binary) regexp '{UUID}'"),
    (
        "cya_item_alias_roles",
        "json_type(`actor_roles_at_time`) = 'ARRAY' and json_length(`actor_roles_at_time`) <= 4 "
        f"and json_contains('{ROLES}',`actor_roles_at_time`)",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_item_alias_bd": "CREATE TRIGGER `cya_item_alias_bd` BEFORE DELETE ON `item_alias` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_item_alias_bi": r"""CREATE TRIGGER cya_item_alias_bi BEFORE INSERT ON item_alias
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='ITEM_ALIAS_CHANGE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'item alias receipt attribution mismatch'; END IF;
END""",
    "cya_item_alias_bu": "CREATE TRIGGER `cya_item_alias_bu` BEFORE UPDATE ON `item_alias` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to drop item_alias while it holds a row: its names and their history would go."""
    model = apps.get_model("cya_checklists", "ItemAlias")
    if model._default_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError(
            "cannot reverse cya_checklists 0003 while item_alias holds rows; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_checklists", "0002_database_rules"),
        ("cya_core", "0002_database_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="ItemAlias",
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
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("name", models.CharField(max_length=60)),
                ("action", models.CharField(max_length=6)),
                ("sequence", models.PositiveIntegerField()),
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
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.item",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "item_alias",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="item_alias_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("item", "sequence"), name="item_alias_item_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="item_alias_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("action__in", ("ADD", "REMOVE"))),
                        name="item_alias_action",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", "\\S")), name="item_alias_name"
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=[sql for _name, sql in FOREIGN_KEYS],
            reverse_sql=[
                f"ALTER TABLE `item_alias` DROP FOREIGN KEY `{name}`"
                for name, _sql in reversed(FOREIGN_KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `item_alias` ADD CONSTRAINT `{name}` CHECK ({condition})"
                for name, condition in CHECKS
            ],
            reverse_sql=[
                f"ALTER TABLE `item_alias` DROP CONSTRAINT `{name}`"
                for name, _condition in reversed(CHECKS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
