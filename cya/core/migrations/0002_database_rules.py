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
        "audit_event",
        "audit_actor_org_fk",
        "ALTER TABLE `audit_event` ADD CONSTRAINT `audit_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "audit_event",
        "audit_command_org_fk",
        "ALTER TABLE `audit_event` ADD CONSTRAINT `audit_command_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "command_receipt",
        "receipt_actor_org_fk",
        "ALTER TABLE `command_receipt` ADD CONSTRAINT `receipt_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "audit_event",
        "audit_new_snapshot",
        "`new_snapshot` is null or json_type(`new_snapshot`) = 'OBJECT' and octet_length(`new_snapshot`) <= 262144 and json_length(`new_snapshot`) = 2 and json_contains_path(`new_snapshot`,'all','$.schema_version','$.values') and json_type(json_extract(`new_snapshot`,'$.schema_version')) = 'INTEGER' and json_extract(`new_snapshot`,'$.schema_version') = 1 and json_type(json_extract(`new_snapshot`,'$.values')) = 'OBJECT'",
    ),
    (
        "audit_event",
        "audit_prior_snapshot",
        "`prior_snapshot` is null or json_type(`prior_snapshot`) = 'OBJECT' and octet_length(`prior_snapshot`) <= 262144 and json_length(`prior_snapshot`) = 2 and json_contains_path(`prior_snapshot`,'all','$.schema_version','$.values') and json_type(json_extract(`prior_snapshot`,'$.schema_version')) = 'INTEGER' and json_extract(`prior_snapshot`,'$.schema_version') = 1 and json_type(json_extract(`prior_snapshot`,'$.values')) = 'OBJECT'",
    ),
    (
        "audit_event",
        "audit_roles",
        'json_type(`roles_at_time`) = \'ARRAY\' and json_length(`roles_at_time`) <= 5 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","ADMINISTRATOR"]\',`roles_at_time`) and (`actor_user_id` is not null or json_length(`roles_at_time`) = 0)',
    ),
    (
        "audit_event",
        "audit_service",
        "`service_identity` is null and `job_key` is null or `actor_user_id` is null and `service_identity` is not null and `job_key` is not null and char_length(trim(`service_identity`)) > 0 and char_length(trim(`job_key`)) > 0",
    ),
    (
        "audit_event",
        "audit_target",
        "`target_type` is null and `target_id` is null or `target_type` is not null and `target_id` is not null and cast(`target_type` as char charset binary) regexp '^[A-Z][A-Z0-9_]*$' and !(cast(`target_type` as char charset binary) regexp '[^A-Z0-9_]') and cast(`target_type` as char charset binary) in ('USER','ORGANIZATION','COMMAND_RECEIPT') and cast(`target_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
    (
        "audit_event",
        "audit_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' and cast(`request_attempt_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' and cast(`correlation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
    (
        "audit_event",
        "audit_values",
        "cast(`action` as char charset binary) regexp '^[A-Z][A-Z0-9_]*$' and !(cast(`action` as char charset binary) regexp '[^A-Z0-9_]') and cast(`outcome` as char charset binary) in ('SUCCEEDED','DENIED','FAILED','OUTCOME_UNKNOWN') and (cast(`outcome` as char charset binary) = 'SUCCEEDED' or `reason_code` is not null) and (`reason_code` is null or cast(`reason_code` as char charset binary) regexp '^[A-Z][A-Z0-9_]*$' and !(cast(`reason_code` as char charset binary) regexp '[^A-Z0-9_]'))",
    ),
    (
        "command_receipt",
        "receipt_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' and cast(`operation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$' and cast(`correlation_id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[1-8][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'",
    ),
    (
        "command_receipt",
        "receipt_values",
        "cast(`command_type` as char charset binary) regexp '^[A-Z][A-Z0-9_]*$' and !(cast(`command_type` as char charset binary) regexp '[^A-Z0-9_]') and cast(`request_digest` as char charset binary) regexp '^[0-9a-f]{64}$' and `result_schema_version` = 1 and `response_status` between 200 and 299 and json_type(`response_body`) = 'OBJECT' and octet_length(`response_body`) <= 262144",
    ),
    (
        "command_receipt",
        "receipt_version",
        "`actor_user_id` is not null and substr(`operation_id`,15,1) = '4' or `actor_user_id` is null and substr(`operation_id`,15,1) = '5' and char_length(trim(`service_identity`)) > 0 and char_length(trim(`job_key`)) > 0",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_audit_event_bd": "CREATE TRIGGER cya_audit_event_bd BEFORE DELETE ON audit_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_audit_attribution_bi": r"""CREATE TRIGGER cya_audit_attribution_bi BEFORE INSERT ON audit_event
FOR EACH ROW BEGIN
IF NEW.command_id IS NOT NULL AND EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id = NEW.command_id AND
 (NOT (r.actor_user_id <=> NEW.actor_user_id) OR
  NOT (BINARY r.service_identity <=> BINARY NEW.service_identity) OR
  NOT (BINARY r.job_key <=> BINARY NEW.job_key) OR
  NOT (r.correlation_id <=> NEW.correlation_id) OR
  NOT (
    BINARY r.command_type = BINARY NEW.action OR (
      BINARY NEW.action IN (
        'ROSTER_CONFLICT_DETECTED',
        'ROSTER_CONFLICT_NOTIFICATION_DELIVERED',
        'ROSTER_CONFLICT_NOTIFICATION_FAILED'
      ) AND BINARY r.command_type = 'RECORD_SESSION_ROSTER_CORRECTION'
    )
  ))) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit attribution mismatch';
END IF;
IF (NEW.target_type = 'USER' AND NOT EXISTS (
 SELECT 1 FROM `user` u WHERE u.id=NEW.target_id AND u.organization_id=NEW.organization_id))
 OR (NEW.target_type = 'ORGANIZATION' AND NEW.target_id <> NEW.organization_id)
 OR (NEW.target_type = 'COMMAND_RECEIPT' AND NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.target_id AND r.organization_id=NEW.organization_id)) THEN
 SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'audit target scope mismatch';
END IF; END""",
    "cya_audit_event_bu": "CREATE TRIGGER cya_audit_event_bu BEFORE UPDATE ON audit_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_command_receipt_bd": "CREATE TRIGGER cya_command_receipt_bd BEFORE DELETE ON command_receipt FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_command_receipt_bu": "CREATE TRIGGER cya_command_receipt_bu BEFORE UPDATE ON command_receipt FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_core's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_core").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_core while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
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
