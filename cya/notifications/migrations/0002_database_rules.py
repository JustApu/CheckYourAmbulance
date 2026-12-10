"""Database rules the models cannot express, carried over from the old migration chain (#501).

The migrations were reset to fresh initial migrations in issue #501 (owner decision, 2026-12-08).
This migration recreates, exactly as the old chain left them, the objects Django does not manage
for this app's tables: organization-pair foreign keys, the removal of single-column indexes the
composite keys cover, CHECK constraints, and triggers. They were copied from a database migrated
through the old chain, and a database built from the new migrations was compared with it (the PR
for #501 records the comparison). The SPEC and design notes cited in the old migrations still
describe each rule; their history is in git, before the reset.

Each SQL statement is its own list item: Django would split a plain string at the semicolons
inside a trigger body. A later migration that changes one of these objects takes its current
text from here, as the old migrations did from their predecessors.
"""

from django.db import migrations

# (table, constraint, statement)
FOREIGN_KEYS = [
    (
        "notification_delivery_event",
        "cya_notif_notification_delivery_event_command_id_org_fk",
        "ALTER TABLE `notification_delivery_event` ADD CONSTRAINT `cya_notif_notification_delivery_event_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_delivery_event",
        "cya_notif_notification_delivery_event_outbox_id_org_fk",
        "ALTER TABLE `notification_delivery_event` ADD CONSTRAINT `cya_notif_notification_delivery_event_outbox_id_org_fk` FOREIGN KEY (organization_id,outbox_id) REFERENCES `notification_outbox` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_outbox",
        "cya_notif_notification_outbox_command_id_org_fk",
        "ALTER TABLE `notification_outbox` ADD CONSTRAINT `cya_notif_notification_outbox_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_outbox",
        "cya_notif_notification_outbox_recipient_user_id_org_fk",
        "ALTER TABLE `notification_outbox` ADD CONSTRAINT `cya_notif_notification_outbox_recipient_user_id_org_fk` FOREIGN KEY (organization_id,recipient_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_pref",
        "cya_notif_notification_pref_user_id_org_fk",
        "ALTER TABLE `notification_pref` ADD CONSTRAINT `cya_notif_notification_pref_user_id_org_fk` FOREIGN KEY (organization_id,user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_read",
        "cya_notif_notification_read_actor_user_id_org_fk",
        "ALTER TABLE `notification_read` ADD CONSTRAINT `cya_notif_notification_read_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_read",
        "cya_notif_notification_read_command_id_org_fk",
        "ALTER TABLE `notification_read` ADD CONSTRAINT `cya_notif_notification_read_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_read",
        "cya_notif_notification_read_outbox_id_org_fk",
        "ALTER TABLE `notification_read` ADD CONSTRAINT `cya_notif_notification_read_outbox_id_org_fk` FOREIGN KEY (organization_id,outbox_id) REFERENCES `notification_outbox` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_requeue",
        "cya_notif_notification_requeue_actor_user_id_org_fk",
        "ALTER TABLE `notification_requeue` ADD CONSTRAINT `cya_notif_notification_requeue_actor_user_id_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_requeue",
        "cya_notif_notification_requeue_command_id_org_fk",
        "ALTER TABLE `notification_requeue` ADD CONSTRAINT `cya_notif_notification_requeue_command_id_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
    (
        "notification_requeue",
        "cya_notif_notification_requeue_outbox_id_org_fk",
        "ALTER TABLE `notification_requeue` ADD CONSTRAINT `cya_notif_notification_requeue_outbox_id_org_fk` FOREIGN KEY (organization_id,outbox_id) REFERENCES `notification_outbox` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
    ),
]

# (table, index, statement that recreates it): the index InnoDB made for a Django
# single-column foreign key. A composite key above starts with the same column, and
# InnoDB drops such an index itself once that key exists, hence IF EXISTS.
REDUNDANT_INDEXES = [
    (
        "notification_delivery_event",
        "notification_deliver_organization_id_db89b8c0_fk_organizat",
        "CREATE INDEX IF NOT EXISTS `notification_deliver_organization_id_db89b8c0_fk_organizat` ON `notification_delivery_event` (`organization_id`)",
    ),
    (
        "notification_pref",
        "notification_pref_organization_id_eb61c4ab_fk_organization_id",
        "CREATE INDEX IF NOT EXISTS `notification_pref_organization_id_eb61c4ab_fk_organization_id` ON `notification_pref` (`organization_id`)",
    ),
    (
        "notification_read",
        "notification_read_organization_id_7e586974_fk_organization_id",
        "CREATE INDEX IF NOT EXISTS `notification_read_organization_id_7e586974_fk_organization_id` ON `notification_read` (`organization_id`)",
    ),
    (
        "notification_requeue",
        "notification_requeue_organization_id_be26efba_fk_organization_id",
        "CREATE INDEX IF NOT EXISTS `notification_requeue_organization_id_be26efba_fk_organization_id` ON `notification_requeue` (`organization_id`)",
    ),
]

# (table, constraint, condition)
CHECKS = [
    (
        "mail_relay",
        "cya_notif_mail_relay_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "notification_delivery_event",
        "cya_notif_notification_delivery_event_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "notification_outbox",
        "cya_notif_notification_outbox_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "notification_policy",
        "cya_notif_notification_policy_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "notification_pref",
        "cya_notif_notification_pref_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "notification_read",
        "cya_notif_notification_read_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "notification_recipient_rule",
        "cya_notif_notification_recipient_rule_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "notification_requeue",
        "cya_notif_notification_requeue_uuid",
        "cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
]

# name -> CREATE TRIGGER statement, in creation (and so firing) order
TRIGGERS = {
    "cya_notification_delivery_event_bd": "CREATE TRIGGER cya_notification_delivery_event_bd BEFORE DELETE ON notification_delivery_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_notification_delivery_bi": r"""CREATE TRIGGER cya_notification_delivery_bi BEFORE INSERT ON notification_delivery_event
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at AND r.command_type='NOTIFICATION_DELIVERY_ATTEMPT' AND r.actor_user_id IS NULL AND r.service_identity IS NOT NULL AND r.job_key IS NOT NULL) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'delivery receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM notification_outbox o WHERE o.id=NEW.outbox_id
 AND o.organization_id=NEW.organization_id AND o.channel='EMAIL' AND o.recorded_at<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'delivery outbox mismatch'; END IF;
END""",
    "cya_notification_delivery_event_bu": "CREATE TRIGGER cya_notification_delivery_event_bu BEFORE UPDATE ON notification_delivery_event FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_notification_outbox_bd": "CREATE TRIGGER cya_notification_outbox_bd BEFORE DELETE ON notification_outbox FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_notification_outbox_bi": r"""CREATE TRIGGER cya_notification_outbox_bi BEFORE INSERT ON notification_outbox
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'outbox receipt attribution mismatch'; END IF;
END""",
    "cya_notification_outbox_bu": "CREATE TRIGGER cya_notification_outbox_bu BEFORE UPDATE ON notification_outbox FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_notification_read_bd": "CREATE TRIGGER cya_notification_read_bd BEFORE DELETE ON notification_read FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_notification_read_bi": r"""CREATE TRIGGER cya_notification_read_bi BEFORE INSERT ON notification_read
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at AND r.command_type='NOTIFICATION_MARK_READ' AND r.actor_user_id <=> NEW.actor_user_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'read receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM notification_outbox o WHERE o.id=NEW.outbox_id
 AND o.organization_id=NEW.organization_id AND o.channel='IN_APP' AND o.recipient_user_id=NEW.actor_user_id
 AND o.recorded_at<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'read outbox mismatch'; END IF;
END""",
    "cya_notification_read_bu": "CREATE TRIGGER cya_notification_read_bu BEFORE UPDATE ON notification_read FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_notification_requeue_bd": "CREATE TRIGGER cya_notification_requeue_bd BEFORE DELETE ON notification_requeue FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "cya_notification_requeue_bi": r"""CREATE TRIGGER cya_notification_requeue_bi BEFORE INSERT ON notification_requeue
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='NOTIFICATION_REQUEUE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requeue receipt attribution mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM notification_outbox o WHERE o.id=NEW.outbox_id
 AND o.organization_id=NEW.organization_id AND o.channel='EMAIL' AND o.recorded_at<=NEW.recorded_at)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requeue outbox mismatch'; END IF;
IF NOT EXISTS (SELECT 1 FROM notification_delivery_event d WHERE d.outbox_id=NEW.outbox_id
 AND d.organization_id=NEW.organization_id AND d.attempt_number=NEW.after_attempt AND d.outcome='GAVE_UP')
 OR EXISTS (SELECT 1 FROM notification_delivery_event d WHERE d.outbox_id=NEW.outbox_id
 AND d.attempt_number>NEW.after_attempt)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'requeue of an email that did not give up'; END IF;
END""",
    "cya_notification_requeue_bu": "CREATE TRIGGER cya_notification_requeue_bu BEFORE UPDATE ON notification_requeue FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
}


def refuse_reverse_with_rows(apps, schema_editor):
    """Refuse to reverse while any of cya_notifications's tables holds a row (issue #501).

    The old chain's refuse-reverse guards each refused while particular rows existed; this one
    refuses while any row of the app exists, so no reversal through the reset migrations drops
    data. It is the migration's last operation, so on reverse it runs first.
    """
    alias = schema_editor.connection.alias
    for model in apps.get_app_config("cya_notifications").get_models(include_auto_created=True):
        if model._meta.managed and model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse cya_notifications while {model._meta.db_table} holds rows (issue #501); "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_notifications", "0001_initial"),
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
                f"DROP INDEX IF EXISTS `{name}` ON `{table}`"
                for table, name, _sql in REDUNDANT_INDEXES
            ],
            reverse_sql=[sql for _table, _name, sql in reversed(REDUNDANT_INDEXES)],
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
