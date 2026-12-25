"""Database rules for property recovery (SPEC 10.13 PROP-9, issue #615): the organization-scoped
keys, the command-receipt insert guards, the order of a recovery's steps, what each line says is
outstanding, and the append-only triggers."""

from django.db import migrations

from cya.core.audit_guard_operation import SyncAuditTargetGuard

ROLES = '\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\''
UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
RECOVERY = "property_recovery"
ITEM = "property_recovery_item"
ORGANIZATION_KEYS = (
    ("actor_user_id", "user", "actor_org_fk"),
    ("command_id", "command_receipt", "command_org_fk"),
)
# (table, constraint prefix, organization-scoped keys)
TABLES = (
    (
        RECOVERY,
        "prop_recovery",
        (
            *ORGANIZATION_KEYS,
            ("recipient_id", "recipient", "recipient_org_fk"),
            ("start_id", RECOVERY, "start_org_fk"),
        ),
    ),
    (
        ITEM,
        "prop_recovery_item",
        (
            *ORGANIZATION_KEYS,
            ("recovery_id", RECOVERY, "recovery_org_fk"),
            ("assignment_id", "property_assignment", "assignment_org_fk"),
        ),
    ),
)

# A row is written only by its own running command (no audit row yet).
RUNNING = """IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ({commands})
 AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recovery step is written by its command';
END IF;
SET command = (SELECT r.command_type FROM command_receipt r WHERE r.id=NEW.command_id);
SET body = (SELECT r.response_body FROM command_receipt r WHERE r.id=NEW.command_id);
"""
STARTS = ("PROPERTY_RECOVERY_START", "RECIPIENT_SET_ACTIVE")
RECOVERY_COMMANDS = (*STARTS, "PROPERTY_RECOVERY_FINISH", "PROPERTY_RECOVERY_CANCEL")
ITEM_COMMANDS = (
    *STARTS,
    "PROPERTY_ASSIGNMENT_ASSIGN",
    "PROPERTY_ASSIGNMENT_RETURN",
    "PROPERTY_ASSIGNMENT_CONVERT",
    "PROPERTY_RECOVERY_EXCEPTION",
)


def _running(commands):
    return RUNNING.format(commands=",".join(f"'{command}'" for command in commands))


def _named(key):
    return f"JSON_UNQUOTE(JSON_EXTRACT(body,'$.{key}'))"


RECOVERY_GUARD = f"""DECLARE command VARCHAR(64);
DECLARE body LONGTEXT;
DECLARE prev_type VARCHAR(9);
DECLARE prev_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin;
DECLARE is_active INT;
{_running(RECOVERY_COMMANDS)}IF NOT CASE command
 WHEN 'PROPERTY_RECOVERY_START' THEN NEW.event_type='STARTED'
  AND {_named("recovery_id")}<=>NEW.id AND {_named("recipient_id")}<=>NEW.recipient_id
 WHEN 'RECIPIENT_SET_ACTIVE' THEN NEW.event_type='STARTED' AND NEW.cause='INACTIVE'
  AND {_named("recipient_id")}<=>NEW.recipient_id
 WHEN 'PROPERTY_RECOVERY_FINISH' THEN NEW.event_type='FINISHED'
  AND {_named("recovery_id")}<=>NEW.start_id
 WHEN 'PROPERTY_RECOVERY_CANCEL' THEN NEW.event_type='CANCELLED'
  AND {_named("recovery_id")}<=>NEW.start_id
 ELSE FALSE END
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recovery step does not match its command';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(x.sequence),0)+1 FROM {RECOVERY} x
 WHERE x.recipient_id=NEW.recipient_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recovery sequence mismatch'; END IF;
SET prev_type = (SELECT x.event_type FROM {RECOVERY} x WHERE x.recipient_id=NEW.recipient_id
 ORDER BY x.sequence DESC LIMIT 1);
SET prev_id = (SELECT x.id FROM {RECOVERY} x WHERE x.recipient_id=NEW.recipient_id
 ORDER BY x.sequence DESC LIMIT 1);
IF NOT CASE NEW.event_type WHEN 'STARTED' THEN COALESCE(prev_type,'')<>'STARTED'
 ELSE COALESCE(prev_type,'')='STARTED' AND NEW.start_id<=>prev_id END
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recovery step is out of order'; END IF;
SET is_active = (SELECT p.active FROM recipient p WHERE p.id=NEW.recipient_id
 AND p.organization_id=NEW.organization_id);
IF (NEW.event_type='STARTED' AND NOT (is_active <=> (NEW.cause='LEAVING')))
 OR (NEW.event_type='CANCELLED' AND NOT (is_active <=> 1))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recovery step contradicts the recipient';
END IF;
IF NEW.event_type='FINISHED' AND EXISTS (SELECT 1 FROM {ITEM} x
 WHERE x.recovery_id=NEW.start_id AND x.outstanding>0
 AND NOT EXISTS (SELECT 1 FROM {ITEM} y WHERE y.recovery_id=x.recovery_id
  AND y.assignment_id=x.assignment_id AND y.sequence>x.sequence)
 AND NOT EXISTS (SELECT 1 FROM {ITEM} e WHERE e.recovery_id=x.recovery_id
  AND e.assignment_id=x.assignment_id AND e.event_type='EXCEPTION'
  AND NOT EXISTS (SELECT 1 FROM {ITEM} l WHERE l.recovery_id=e.recovery_id
   AND l.assignment_id=e.assignment_id AND l.event_type='LISTED' AND l.sequence>e.sequence)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recovery ends with every line settled';
END IF;"""

ITEM_GUARD = f"""DECLARE command VARCHAR(64);
DECLARE body LONGTEXT;
DECLARE previous BIGINT UNSIGNED;
DECLARE actual BIGINT UNSIGNED;
{_running(ITEM_COMMANDS)}IF NOT CASE command
 WHEN 'PROPERTY_RECOVERY_START' THEN NEW.event_type='LISTED'
  AND {_named("recovery_id")}<=>NEW.recovery_id
 WHEN 'RECIPIENT_SET_ACTIVE' THEN NEW.event_type='LISTED' AND EXISTS (SELECT 1
  FROM {RECOVERY} s WHERE s.id=NEW.recovery_id AND s.command_id=NEW.command_id)
 WHEN 'PROPERTY_ASSIGNMENT_ASSIGN' THEN NEW.event_type='LISTED'
  AND {_named("assignment_id")}<=>NEW.assignment_id
 WHEN 'PROPERTY_ASSIGNMENT_RETURN' THEN NEW.event_type='RECOVERED'
  AND {_named("assignment_id")}<=>NEW.assignment_id
 WHEN 'PROPERTY_ASSIGNMENT_CONVERT' THEN NEW.event_type IN ('LISTED','REMOVED')
  AND {_named("assignment_id")}<=>NEW.assignment_id
 WHEN 'PROPERTY_RECOVERY_EXCEPTION' THEN NEW.event_type='EXCEPTION'
  AND {_named("recovery_id")}<=>NEW.recovery_id
  AND {_named("assignment_id")}<=>NEW.assignment_id
 ELSE FALSE END
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a recovery line does not match its command';
END IF;
IF NOT EXISTS (SELECT 1 FROM {RECOVERY} s JOIN property_assignment g
 ON g.id=NEW.assignment_id AND g.organization_id=s.organization_id
 AND g.recipient_id=s.recipient_id
 WHERE s.id=NEW.recovery_id AND s.organization_id=NEW.organization_id
 AND s.event_type='STARTED'
 AND NOT EXISTS (SELECT 1 FROM {RECOVERY} e WHERE e.start_id=s.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a line is the recipient''s, in an open recovery';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(x.sequence),0)+1 FROM {ITEM} x
 WHERE x.recovery_id=NEW.recovery_id AND x.assignment_id=NEW.assignment_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recovery line sequence mismatch'; END IF;
SET previous = COALESCE((SELECT x.outstanding FROM {ITEM} x WHERE x.recovery_id=NEW.recovery_id
 AND x.assignment_id=NEW.assignment_id ORDER BY x.sequence DESC LIMIT 1),0);
SET actual = (SELECT COALESCE(v.outstanding_quantity,
  IF(v.event_type='RETURNED' OR v.kind='PERMANENT',0,1)) FROM property_assignment_event v
 WHERE v.assignment_id=NEW.assignment_id ORDER BY v.sequence DESC LIMIT 1);
IF NOT (actual <=> NEW.outstanding) OR NOT CASE NEW.event_type
 WHEN 'LISTED' THEN NEW.outstanding>previous
 WHEN 'EXCEPTION' THEN NEW.outstanding=previous
 ELSE NEW.outstanding<previous END
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a line states what is outstanding'; END IF;"""

GUARDS = {RECOVERY: RECOVERY_GUARD, ITEM: ITEM_GUARD}


def _forward():
    statements = []
    for table, prefix, keys in TABLES:
        for column, target, suffix in keys:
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
        statements.append(
            f"CREATE TRIGGER `cya_{table}_bi` BEFORE INSERT ON `{table}` FOR EACH ROW BEGIN\n"
            f"{GUARDS[table]}\nEND"
        )
    return statements


def _reverse():
    statements = []
    for table, prefix, keys in reversed(TABLES):
        statements += [
            f"DROP TRIGGER IF EXISTS `cya_{table}_{suffix}`" for suffix in ("bi", "bd", "bu")
        ]
        statements += [
            f"ALTER TABLE `{table}` DROP CONSTRAINT `{prefix}_{suffix}`"
            for suffix in ("roles", "custom", "uuid")
        ]
        statements += [
            f"ALTER TABLE `{table}` DROP FOREIGN KEY `{prefix}_{suffix}`"
            for _column, _target, suffix in reversed(keys)
        ]
    return statements


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    for name in ("PropertyRecoveryItem", "PropertyRecovery"):
        if apps.get_model("cya_inventory", name)._default_manager.using(alias).exists():
            raise RuntimeError("cannot reverse while property recoveries hold rows (issue #615)")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0011_property_recovery")]

    operations = [
        migrations.RunSQL(sql=_forward(), reverse_sql=_reverse()),
        SyncAuditTargetGuard(reverse_drops=("PROPERTY_RECOVERY",)),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
