"""Database rules for the archive and legal-hold tables (SPEC 10.12 IRP-5, issue #606): the
organization-scoped keys, the command-receipt insert guards and the append-only triggers."""

from django.db import migrations

from cya.core.audit_guard_operation import SyncAuditTargetGuard

# (table, constraint prefix)
TABLES = (
    ("inventory_archive_rule", "inv_arch_rule"),
    ("archive_event", "archive_evt"),
    ("legal_hold", "legal_hold"),
)
ROLES = '\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\''
UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"

# A row is written only by its own command, while it runs (no audit row yet). The archive job has
# no user, so the actor is compared null-safely.
RECEIPT = """IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id<=>NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at AND r.command_type IN ({commands})
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.id'))=NEW.id
  AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'archive history is written by its command';
END IF;"""

GUARDS = {
    "inventory_archive_rule": (
        RECEIPT.format(commands="'INVENTORY_ARCHIVE_RULE_SET'"),
        """IF NEW.revision <> (
 SELECT IFNULL(MAX(x.revision),0)+1 FROM inventory_archive_rule x
  WHERE x.organization_id=NEW.organization_id AND x.record_type=NEW.record_type)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'archive rule revision mismatch'; END IF;""",
    ),
    "archive_event": (
        RECEIPT.format(
            commands="'INVENTORY_ARCHIVE_RECORD','INVENTORY_ARCHIVE_JOB','INVENTORY_RESTORE_RECORD'"
        ),
        """IF (NEW.event_type='RESTORED') <> EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.command_type='INVENTORY_RESTORE_RECORD')
 OR (NEW.actor_user_id IS NULL) <> EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.command_type='INVENTORY_ARCHIVE_JOB')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'archive event does not match its command';
END IF;""",
        """IF NEW.sequence <> (
 SELECT IFNULL(MAX(x.sequence),0)+1 FROM archive_event x
  WHERE x.organization_id=NEW.organization_id AND x.record_type=NEW.record_type
   AND x.record_id=NEW.record_id)
 OR NEW.event_type <> IF(NEW.sequence MOD 2 = 1,'ARCHIVED','RESTORED')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'archive event sequence mismatch'; END IF;""",
    ),
    "legal_hold": (
        RECEIPT.format(commands="'INVENTORY_LEGAL_HOLD_PLACE','INVENTORY_LEGAL_HOLD_RELEASE'"),
        """IF NOT (
 (NEW.sequence=1 AND NEW.event_type='PLACED' AND NOT EXISTS (
   SELECT 1 FROM legal_hold h WHERE h.hold_id=NEW.hold_id))
 OR (NEW.sequence=2 AND NEW.event_type='RELEASED' AND EXISTS (
   SELECT 1 FROM legal_hold h WHERE h.hold_id=NEW.hold_id AND h.sequence=1
    AND h.organization_id=NEW.organization_id AND h.record_type=NEW.record_type
    AND h.record_id=NEW.record_id)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a hold is placed once and released once';
END IF;""",
    ),
}


def _forward():
    statements = []
    for table, prefix in TABLES:
        for column, target, suffix in (
            ("actor_user_id", "user", "actor_org_fk"),
            ("command_id", "command_receipt", "command_org_fk"),
        ):
            statements.append(
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_{suffix}` FOREIGN KEY "
                f"(`organization_id`,`{column}`) REFERENCES `{target}` (`organization_id`,`id`) "
                "ON DELETE RESTRICT ON UPDATE RESTRICT"
            )
        for suffix, condition in (
            ("uuid", f"cast(`id` as char charset binary) regexp {UUID}"),
            ("custom", "json_type(`actor_custom_roles_at_time`) = 'ARRAY'"),
            (
                "roles",
                "json_type(`actor_roles_at_time`) = 'ARRAY' and "
                "json_length(`actor_roles_at_time`) <= 6 and "
                f"json_contains({ROLES},`actor_roles_at_time`)",
            ),
        ):
            statements.append(
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_{suffix}` CHECK ({condition})"
            )
        for event, suffix in (("UPDATE", "bu"), ("DELETE", "bd")):
            statements.append(
                f"CREATE TRIGGER `cya_{table}_{suffix}` BEFORE {event} ON `{table}` FOR EACH ROW "
                "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
            )
        body = "\n".join(GUARDS[table])
        statements.append(
            f"CREATE TRIGGER `cya_{table}_bi` BEFORE INSERT ON `{table}` FOR EACH ROW BEGIN\n"
            f"{body}\nEND"
        )
    return statements


def _reverse():
    statements = []
    for table, prefix in reversed(TABLES):
        statements += [
            f"DROP TRIGGER IF EXISTS `cya_{table}_{suffix}`" for suffix in ("bi", "bd", "bu")
        ]
        statements += [
            f"ALTER TABLE `{table}` DROP CONSTRAINT `{prefix}_{suffix}`"
            for suffix in ("roles", "custom", "uuid")
        ]
        statements += [
            f"ALTER TABLE `{table}` DROP FOREIGN KEY `{prefix}_{suffix}`"
            for suffix in ("command_org_fk", "actor_org_fk")
        ]
    return statements


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    for name in ("InventoryArchiveRule", "ArchiveEvent", "LegalHold"):
        if apps.get_model("cya_inventory", name)._default_manager.using(alias).exists():
            raise RuntimeError("cannot reverse while archive history holds rows (issue #606)")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0003_inventory_archive")]

    operations = [
        migrations.RunSQL(sql=_forward(), reverse_sql=_reverse()),
        SyncAuditTargetGuard(
            reverse_drops=("INVENTORY_ARCHIVE_RULE", "ARCHIVE_EVENT", "LEGAL_HOLD")
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
