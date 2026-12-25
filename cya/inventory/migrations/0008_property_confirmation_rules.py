"""Database rules for acknowledgment and possession verification (SPEC 10.13 PROP-7, PROP-8, issue
#614): the organization-scoped keys, the command-receipt insert guards, the order of a request's
steps and the append-only triggers."""

from django.db import migrations

from cya.core.audit_guard_operation import SyncAuditTargetGuard

ROLES = '\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\''
UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
POLICY = "property_confirmation_policy"
SERVICE = "worker.property_confirmations"
ORGANIZATION_KEYS = (
    ("actor_user_id", "user", "actor_org_fk"),
    ("command_id", "command_receipt", "command_org_fk"),
)
CONFIRMATION_KEYS = (
    *ORGANIZATION_KEYS,
    ("assignment_id", "property_assignment", "assignment_org_fk"),
    ("policy_id", POLICY, "policy_org_fk"),
)
# (table, constraint prefix, organization-scoped keys)
TABLES = (
    (
        POLICY,
        "prop_conf_policy",
        (*ORGANIZATION_KEYS, ("item_id", "catalog_item", "item_org_fk")),
    ),
    (
        "property_acknowledgment",
        "prop_ack",
        (*CONFIRMATION_KEYS, ("request_id", "property_acknowledgment", "request_org_fk")),
    ),
    (
        "possession_verification",
        "poss_ver",
        (*CONFIRMATION_KEYS, ("request_id", "possession_verification", "request_org_fk")),
    ),
)

POLICY_GUARD = f"""IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='PROPERTY_CONFIRMATION_POLICY_SET'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.policy_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'confirmation policy attribution mismatch'; END IF;
IF NEW.revision <> (SELECT COALESCE(MAX(p.revision),0)+1 FROM {POLICY} p
 WHERE p.organization_id=NEW.organization_id AND p.need=NEW.need AND p.scope=NEW.scope
 AND p.item_id <=> NEW.item_id AND BINARY p.category <=> BINARY NEW.category)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'confirmation policy revision mismatch'; END IF;
IF NEW.scope='ITEM' AND NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode IN ('RETURNABLE','INDIVIDUAL'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an item confirmation policy is for property';
END IF;"""

# A step is written only by its own running command (no audit row yet), whose response names the
# assignment. The job has no user, so the actor is compared null-safely.
STEP_GUARD = """IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id<=>NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type IN ({commands})
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.assignment_id'))=NEW.assignment_id
 AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a confirmation step is written by its command';
END IF;
SET command = (SELECT r.command_type FROM command_receipt r WHERE r.id=NEW.command_id);
IF NOT ({pairs})
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a confirmation step does not match its command';
END IF;
IF command='PROPERTY_CONFIRMATION_JOB' AND NOT EXISTS (SELECT 1 FROM command_receipt r
 WHERE r.id=NEW.command_id AND r.actor_user_id IS NULL AND r.service_identity='{service}')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'the confirmation job writes as its service';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_assignment g WHERE g.id=NEW.assignment_id
 AND g.organization_id=NEW.organization_id AND g.assignee_kind='RECIPIENT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only a recipient confirms property'; END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(x.sequence),0)+1 FROM {table} x
 WHERE x.assignment_id=NEW.assignment_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'confirmation sequence mismatch'; END IF;
SET prev_type = (SELECT x.event_type FROM {table} x WHERE x.assignment_id=NEW.assignment_id
 AND x.event_type<>'REMINDED' ORDER BY x.sequence DESC LIMIT 1);
SET open_request = (SELECT x.id FROM {table} x WHERE x.assignment_id=NEW.assignment_id
 AND x.event_type='REQUESTED' ORDER BY x.sequence DESC LIMIT 1);
IF NOT CASE NEW.event_type
 WHEN 'REQUESTED' THEN prev_type IS NULL OR prev_type IN ({before_request})
 WHEN 'EXEMPTED' THEN prev_type IS NULL OR prev_type IN ('REQUESTED','MISSED')
 WHEN 'MISSED' THEN COALESCE(prev_type,'')='REQUESTED' AND NEW.request_id<=>open_request
 ELSE COALESCE(prev_type,'') IN ('REQUESTED','MISSED') AND NEW.request_id<=>open_request END
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a confirmation step is out of order'; END IF;"""

DECLARE = """DECLARE command VARCHAR(64);
DECLARE prev_type VARCHAR(9);
DECLARE open_request CHAR(36) CHARACTER SET ascii COLLATE ascii_bin;
"""


def _step_guard(table, pairs, before_request):
    commands = ",".join(f"'{command}'" for command in dict.fromkeys(c for c, _types in pairs))
    return DECLARE + STEP_GUARD.format(
        table=table,
        service=SERVICE,
        commands=commands,
        pairs=" OR ".join(
            f"(command='{command}' AND NEW.event_type IN ({types}))" for command, types in pairs
        ),
        before_request=before_request,
    )


ENDINGS = (
    ("PROPERTY_ASSIGNMENT_RETURN", "'CLOSED'"),
    ("PROPERTY_ASSIGNMENT_CONVERT", "'CLOSED'"),
    ("PROPERTY_CONFIRMATION_RECORD", "'CONFIRMED'"),
)
GUARDS = {
    POLICY: POLICY_GUARD,
    "property_acknowledgment": _step_guard(
        "property_acknowledgment",
        (
            ("PROPERTY_ASSIGNMENT_ASSIGN", "'REQUESTED'"),
            ("PROPERTY_ACKNOWLEDGMENT_SET", "'REQUESTED','EXEMPTED'"),
            *ENDINGS,
            ("PROPERTY_CONFIRMATION_JOB", "'REMINDED','MISSED'"),
        ),
        "'EXEMPTED'",
    ),
    "possession_verification": _step_guard(
        "possession_verification",
        (*ENDINGS, ("PROPERTY_CONFIRMATION_JOB", "'REQUESTED','REMINDED','MISSED','CLOSED'")),
        "'CONFIRMED','MISSED','CLOSED'",
    ),
}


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
    for name in ("PropertyAcknowledgment", "PossessionVerification", "PropertyConfirmationPolicy"):
        if apps.get_model("cya_inventory", name)._default_manager.using(alias).exists():
            raise RuntimeError("cannot reverse while property confirmations hold rows (issue #614)")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0007_property_confirmations")]

    operations = [
        migrations.RunSQL(sql=_forward(), reverse_sql=_reverse()),
        SyncAuditTargetGuard(reverse_drops=("PROPERTY_CONFIRMATION_POLICY",)),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
