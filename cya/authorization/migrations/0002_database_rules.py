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
        "role_grant",
        "role_actor_org_fk",
        "ALTER TABLE `role_grant` ADD CONSTRAINT `role_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "role_grant",
        "role_command_org_fk",
        "ALTER TABLE `role_grant` ADD CONSTRAINT `role_command_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "role_grant",
        "role_prior_org_fk",
        "ALTER TABLE `role_grant` ADD CONSTRAINT `role_prior_org_fk` FOREIGN KEY (organization_id,prior_grant_id) REFERENCES `role_grant` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "role_grant",
        "role_user_org_fk",
        "ALTER TABLE `role_grant` ADD CONSTRAINT `role_user_org_fk` FOREIGN KEY (organization_id,user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "role_grant",
        "role_actor_roles",
        'json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`) and (`actor_user_id` is not null or json_length(`actor_roles_at_time`) = 0)',
    ),
    (
        "role_grant",
        "role_codes",
        "cast(`role` as char charset binary) in ('CREW','EMT','SUPERVISOR','SUPPLY_OFFICER','ADMINISTRATOR') and cast(`action` as char charset binary) in ('GRANT','REVOKE')",
    ),
    (
        "role_grant",
        "role_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_role_delete": "CREATE TRIGGER cya_role_delete BEFORE DELETE ON role_grant FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_role_integrity_bi": r"""CREATE TRIGGER cya_role_integrity_bi BEFORE INSERT ON role_grant
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND (r.actor_user_id <=> NEW.actor_user_id)
 AND r.recorded_at=NEW.recorded_at
 AND r.command_type IN ('ROLE_CHANGE', 'ROLE_CHANGES', 'INITIAL_CREW', 'BOOTSTRAP_ADMINISTRATOR',
 'INITIAL_EMT', 'USER_ACCOUNTS_CREATE', 'RECOVER_ADMINISTRATOR')) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'role receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(g.sequence),0)+1 FROM role_grant g WHERE g.user_id=NEW.user_id) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'role sequence mismatch';
END IF;
IF BINARY NEW.action='REVOKE' AND NOT EXISTS (
 SELECT 1 FROM role_grant g WHERE g.id=NEW.prior_grant_id AND g.user_id=NEW.user_id
 AND g.organization_id=NEW.organization_id AND BINARY g.role=BINARY NEW.role
 AND BINARY g.action='GRANT') THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'role revocation mismatch';
END IF;
IF BINARY NEW.action='GRANT' AND EXISTS (
 SELECT 1 FROM role_grant g WHERE g.user_id=NEW.user_id
 AND (BINARY g.role=BINARY NEW.role OR (BINARY g.role IN ('CREW','EMT') AND BINARY NEW.role IN ('CREW','EMT')))
 AND BINARY g.action='GRANT' AND NOT EXISTS (
 SELECT 1 FROM role_grant r WHERE r.prior_grant_id=g.id)) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'role already granted';
END IF;
END""",
    "cya_role_update": "CREATE TRIGGER cya_role_update BEFORE UPDATE ON role_grant FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_authorization's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_authorization").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_authorization while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_authorization", "0001_initial"),
        ("cya_core", "0001_initial"),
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
