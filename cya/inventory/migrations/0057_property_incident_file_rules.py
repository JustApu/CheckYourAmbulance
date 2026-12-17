"""Command-bound, append-only incident files and the PROPERTY_INCIDENT_FILE audit target (SPEC
PHO-10, PHO-7, AUD-1; issue #617 part B; MariaDB 11.8).

- A file is added by PROPERTY_INCIDENT_FILE_ADD, by its actor at its instant, to an open incident,
  with the stored file the same command wrote, next in the incident's sequence, while the
  incident holds fewer than ten files that are not removed (PHO-10).
- A removal is PROPERTY_INCIDENT_FILE_REMOVE's event for that file, once, with a reason.
- Both tables are append-only; their references stay inside the agency.

Starting point, to re-check if this is renumbered: the audit rewrite starts from the latest
audit-target writer, 0055_property_condition_incident_rules.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
_assets = importlib.import_module("cya.inventory.migrations.0043_property_assignment_rules")
# The latest migration that extends the audit target (PROPERTY_CONDITION, PROPERTY_INCIDENT).
_audit = importlib.import_module("cya.inventory.migrations.0055_property_condition_incident_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
ROLES = _withdrawals.ROLES
_append_only = _withdrawals._append_only
_rewrite = _assets._rewrite

ADD = "PROPERTY_INCIDENT_FILE_ADD"
REMOVE = "PROPERTY_INCIDENT_FILE_REMOVE"
COMMAND_TYPES = (ADD, REMOVE)
TARGET = "PROPERTY_INCIDENT_FILE"
MAX_FILES = 10


def _identity(table, prefix):
    return [
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_uuid` CHECK "
        f"(cast(`id` as char charset binary) {UUID})",
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_op_uuid` CHECK "
        f"(cast(`operation_id` as char charset binary) {UUID})",
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_roles` CHECK {ROLES}",
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_custom` "
        "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
        _tenant_fk(table, "command_id", "command_receipt", f"{prefix}_command_org_fk"),
        _tenant_fk(table, "actor_user_id", "user", f"{prefix}_actor_org_fk"),
    ]


_NOT_REMOVED = (
    "NOT EXISTS (SELECT 1 FROM property_incident_file_event x WHERE x.file_id=f.id"
    " AND x.event_type='REMOVE')"
)

FILE_INSERT_TRIGGER = rf"""CREATE TRIGGER `cya_property_incident_file_bi` BEFORE INSERT
ON `property_incident_file`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND r.command_type='{ADD}'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.incident_id'))=NEW.incident_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.file_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file attribution mismatch';
END IF;
IF NOT EXISTS (SELECT 1 FROM stored_file s WHERE s.id=NEW.stored_file_id
 AND s.organization_id=NEW.organization_id AND s.command_id=NEW.command_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident file is the stored file its command wrote';
END IF;
IF NOT EXISTS (SELECT 1 FROM property_incident i WHERE i.id=NEW.incident_id
 AND i.organization_id=NEW.organization_id AND i.status='OPEN')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'files are added to an open incident';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(f.sequence),0)+1 FROM property_incident_file f
 WHERE f.incident_id=NEW.incident_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file sequence mismatch'; END IF;
IF (SELECT COUNT(*) FROM property_incident_file f WHERE f.incident_id=NEW.incident_id
 AND {_NOT_REMOVED}) >= {MAX_FILES}
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an incident holds at most ten files';
END IF;
END"""

FILE_EVENT_TRIGGER = rf"""CREATE TRIGGER `cya_property_incident_fevt_bi` BEFORE INSERT
ON `property_incident_file_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND NEW.event_type='REMOVE' AND r.command_type='{REMOVE}'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.file_id'))=NEW.file_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_incident_file_event e
 WHERE e.file_id=NEW.file_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file event sequence mismatch'; END IF;
END"""

SQL = [
    *_identity("property_incident_file", "cya_property_incident_file"),
    _tenant_fk(
        "property_incident_file",
        "incident_id",
        "property_incident",
        "cya_property_incident_file_inc_org_fk",
    ),
    _tenant_fk(
        "property_incident_file",
        "stored_file_id",
        "stored_file",
        "cya_property_incident_file_sf_org_fk",
    ),
    FILE_INSERT_TRIGGER,
    *_append_only("property_incident_file", "cya_property_incident_file"),
    *_identity("property_incident_file_event", "cya_property_incident_fevt"),
    _tenant_fk(
        "property_incident_file_event",
        "file_id",
        "property_incident_file",
        "cya_property_incident_fevt_file_org_fk",
    ),
    FILE_EVENT_TRIGGER,
    *_append_only("property_incident_file_event", "cya_property_incident_fevt"),
]


# Audit target -----------------------------------------------------------------------------------

KEPT_TARGETS = (*_audit.KEPT_TARGETS, *_audit.TARGETS)
_CHECK_TAIL = "'PROPERTY_CONDITION','PROPERTY_INCIDENT')"
_GUARD_TAIL = (
    " SELECT 1 FROM property_incident pi WHERE pi.id=NEW.target_id AND "
    "pi.organization_id=NEW.organization_id)) THEN"
)
AUDIT_TARGET_CHECK = _rewrite(
    _audit.AUDIT_TARGET_CHECK,
    [(_CHECK_TAIL, f"'PROPERTY_CONDITION','PROPERTY_INCIDENT','{TARGET}')")],
    "audit target check",
)
CREATE_AUDIT_TARGET_GUARD = _rewrite(
    _audit.CREATE_AUDIT_TARGET_GUARD,
    [
        (
            _GUARD_TAIL,
            " SELECT 1 FROM property_incident pi WHERE pi.id=NEW.target_id AND "
            "pi.organization_id=NEW.organization_id))\n"
            f" OR (NEW.target_type = '{TARGET}' AND NOT EXISTS (\n"
            " SELECT 1 FROM property_incident_file pf WHERE pf.id=NEW.target_id AND "
            "pf.organization_id=NEW.organization_id)) THEN",
        )
    ],
    "audit target guard",
)
if any(
    text.count(f"'{TARGET}'") != 1 for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
) or any(
    f"'{kept}'" not in text
    for kept in KEPT_TARGETS
    for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
):
    raise RuntimeError("incident file audit target rewrite did not apply")

AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _audit.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_audit.AUDIT_TARGET_CHECK})",
]


def refuse_reverse_with_file_rows(apps, schema_editor):
    """Refuse to reverse while incident files, their removals, audit events of the new target or
    receipts of the new commands exist: dropping them would orphan the ids that history names."""
    alias = schema_editor.connection.alias
    for name in ("PropertyIncidentFile", "PropertyIncidentFileEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse incident files while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type=TARGET).exists():
        raise RuntimeError(
            "cannot reverse incident files while audit events refer to them; "
            "restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type__in=COMMAND_TYPES).exists():
        raise RuntimeError(
            "cannot reverse incident files while command receipts of their commands exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0056_property_incident_files")]

    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_file_rows),
    ]
