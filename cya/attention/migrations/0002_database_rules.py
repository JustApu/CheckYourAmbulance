"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: organization-pair foreign keys, CHECK constraints, and triggers. They were
copied from a database migrated through the old chain, and a database built from the new migrations
was compared with it (the PR for #501 records the comparison). The SPEC and design notes cited in
the old migrations still describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "user_preference",
        "cya_user_preference_user_org_fk",
        "ALTER TABLE `user_preference` ADD CONSTRAINT `cya_user_preference_user_org_fk` FOREIGN KEY (organization_id,user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "user_preference",
        "cya_user_preference_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_user_preference_immutable_bu": "CREATE TRIGGER `cya_user_preference_immutable_bu` BEFORE UPDATE ON `user_preference` FOR EACH ROW BEGIN IF NOT (BINARY OLD.`id` <=> BINARY NEW.`id`) OR NOT (BINARY OLD.`organization_id` <=> BINARY NEW.`organization_id`) OR NOT (BINARY OLD.`user_id` <=> BINARY NEW.`user_id`) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable header fields'; END IF; END",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_attention's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_attention").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_attention while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_attention", "0001_initial"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[sql for _table, _name, sql in FOREIGN_KEYS],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`"
                for table, name, _sql in reversed(FOREIGN_KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` CHECK ({condition})"
                for table, name, condition in CHECKS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`"
                for table, name, _condition in reversed(CHECKS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
