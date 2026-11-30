"""Issue #278 option B pilot: drop check_obligation_link's duplicate single-column foreign keys.

check_obligation_link referenced command_receipt, user, obligation and shared_satisfaction_rule
twice: once by Django's single-column foreign key, with its own (column) index, and once by the
organization-pair foreign key added in 0004 (cya_check_link_*_fk), with its
(organization_id, column) index. The organization-pair key is the stronger constraint (same
parent row, same organization), and every application query on this table either filters by
organization first or goes through (check_id, ...). So the single-column keys and their indexes
only cost every insert four more index updates.

This drops them. Integrity is unchanged: each column stays enforced by its organization-pair
key, and an organization-pair key with a NULL shared_rule_id is not checked, exactly as the
single-column key was not. The constraints are found by column, not by Django's generated name.
Dropping a foreign key and an index changes no rows and runs in place. Reversal re-creates the
four keys and indexes under Django's names.
"""

import django.db.models.deletion
from django.db import migrations, models

TABLE = "check_obligation_link"

# column -> (Django's constraint and index name, referenced table)
SINGLE_COLUMN_KEYS = {
    "command_id": (
        "check_obligation_link_command_id_3b4aa829_fk_command_receipt_id",
        "command_receipt",
    ),
    "actor_user_id": ("check_obligation_link_actor_user_id_ed5462cd_fk_user_id", "user"),
    "obligation_id": (
        "check_obligation_link_obligation_id_b7234f25_fk_obligation_id",
        "obligation",
    ),
    "shared_rule_id": (
        "check_obligation_lin_shared_rule_id_5765aa6b_fk_shared_sa",
        "shared_satisfaction_rule",
    ),
}


def _single_column_keys(cursor, column):
    """(name, referenced table, referenced column) of each foreign key on TABLE whose only column
    is `column`."""
    cursor.execute(
        "SELECT k.CONSTRAINT_NAME, MAX(k.REFERENCED_TABLE_NAME), MAX(k.REFERENCED_COLUMN_NAME) "
        "FROM information_schema.KEY_COLUMN_USAGE k "
        "JOIN information_schema.REFERENTIAL_CONSTRAINTS r "
        "ON r.CONSTRAINT_SCHEMA = k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME = k.CONSTRAINT_NAME "
        "AND r.TABLE_NAME = k.TABLE_NAME "
        "WHERE k.TABLE_SCHEMA = DATABASE() AND k.TABLE_NAME = %s "
        "GROUP BY k.CONSTRAINT_NAME "
        "HAVING COUNT(*) = 1 AND MAX(k.COLUMN_NAME) = %s",
        [TABLE, column],
    )
    return [tuple(row) for row in cursor.fetchall()]


def _single_column_indexes(cursor, column):
    """Names of the non-unique indexes on TABLE whose only column is `column`."""
    cursor.execute(
        "SELECT INDEX_NAME FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND NON_UNIQUE = 1 "
        "GROUP BY INDEX_NAME HAVING COUNT(*) = 1 AND MAX(COLUMN_NAME) = %s",
        [TABLE, column],
    )
    return [row[0] for row in cursor.fetchall()]


def drop_single_column_keys(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        # Find and check every key and index first, so that a schema that differs from what this
        # migration expects is refused before anything is dropped (MariaDB DDL is not
        # transactional, and a partly applied drop could not simply be retried).
        drops = []
        for column, (_name, parent) in SINGLE_COLUMN_KEYS.items():
            keys = _single_column_keys(cursor, column)
            if len(keys) != 1:
                raise RuntimeError(
                    f"{TABLE}.{column}: expected one single-column foreign key, found {keys}"
                )
            if keys[0][1:] != (parent, "id"):
                raise RuntimeError(
                    f"{TABLE}.{column}: expected its single-column foreign key to reference "
                    f"{parent}.id, found {keys[0]}"
                )
            indexes = _single_column_indexes(cursor, column)
            if len(indexes) != 1:
                raise RuntimeError(
                    f"{TABLE}.{column}: expected one single-column index, found {indexes}"
                )
            drops.append(f"DROP FOREIGN KEY `{keys[0][0]}`")
            drops.append(f"DROP INDEX `{indexes[0]}`")
        # One statement, so the keys and indexes go together or not at all: if it fails, the
        # schema is unchanged and the migration can simply be run again.
        cursor.execute(
            f"ALTER TABLE `{TABLE}` " + ", ".join(drops) + ", ALGORITHM=INPLACE, LOCK=NONE"
        )


def restore_single_column_keys(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        adds = []
        for column, (name, parent) in SINGLE_COLUMN_KEYS.items():
            adds.append(f"ADD INDEX `{name}` (`{column}`)")
            adds.append(
                f"ADD CONSTRAINT `{name}` FOREIGN KEY (`{column}`) REFERENCES `{parent}` (`id`)"
            )
        cursor.execute(f"ALTER TABLE `{TABLE}` " + ", ".join(adds))


class Migration(migrations.Migration):
    dependencies = [
        ("cya_checks", "0023_paper_invalidation"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunPython(drop_single_column_keys, restore_single_column_keys),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="checkobligationlink",
                    name="command",
                    field=models.ForeignKey(
                        db_constraint=False,
                        db_index=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                migrations.AlterField(
                    model_name="checkobligationlink",
                    name="actor_user",
                    field=models.ForeignKey(
                        db_constraint=False,
                        db_index=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                migrations.AlterField(
                    model_name="checkobligationlink",
                    name="obligation",
                    field=models.ForeignKey(
                        db_constraint=False,
                        db_index=False,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="check_links",
                        to="cya_obligations.obligation",
                    ),
                ),
                migrations.AlterField(
                    model_name="checkobligationlink",
                    name="shared_rule",
                    field=models.ForeignKey(
                        db_constraint=False,
                        db_index=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_obligations.sharedsatisfactionrule",
                    ),
                ),
            ],
        ),
    ]
