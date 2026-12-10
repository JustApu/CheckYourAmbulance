"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: CHECK constraints and triggers. They were copied from a database migrated
through the old chain, and a database built from the new migrations was compared with it (the PR
for #501 records the comparison). The SPEC and design notes cited in the old migrations still
describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, constraint, condition)
CHECKS = [
    (
        "organization",
        "org_uuid",
        "`id` regexp cast('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' as char charset binary)",
    ),
    (
        "user",
        "user_identity_nonempty",
        "`idp_issuer` is null and `idp_subject` is null or `idp_issuer` is not null and `idp_subject` is not null and char_length(trim(`idp_issuer`)) > 0 and char_length(trim(`idp_subject`)) > 0",
    ),
    (
        "user",
        "user_uuid",
        "`id` regexp cast('^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' as char charset binary)",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "organization_identity_immutable": r"""CREATE TRIGGER organization_identity_immutable BEFORE UPDATE ON organization FOR EACH ROW
IF NOT (BINARY OLD.id <=> BINARY NEW.id) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Organization identity is immutable';
END IF""",
    "user_retain_attribution": r"""CREATE TRIGGER user_retain_attribution BEFORE DELETE ON `user` FOR EACH ROW
SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Retain inactive user attribution'""",
    "user_identity_immutable": r"""CREATE TRIGGER user_identity_immutable BEFORE UPDATE ON `user` FOR EACH ROW
IF NOT (BINARY OLD.id <=> BINARY NEW.id)
   OR NOT (BINARY OLD.organization_id <=> BINARY NEW.organization_id)
   OR (NOT (OLD.idp_issuer IS NULL AND OLD.idp_subject IS NULL)
       AND (NOT (BINARY OLD.idp_issuer <=> BINARY NEW.idp_issuer)
            OR NOT (BINARY OLD.idp_subject <=> BINARY NEW.idp_subject))) THEN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Identity anchors are immutable';
END IF""",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_accounts's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_accounts").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_accounts while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
    ]

    operations = [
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
