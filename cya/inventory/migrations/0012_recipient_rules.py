"""Tenant references, immutable recipient history, no deletion and the RECIPIENT audit target
(SPEC 10.13 PROP-4, issue #612; MariaDB 11.8)."""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID

AUDIT_TARGET_CHECK = _suppliers.AUDIT_TARGET_CHECK.replace(
    "'CATALOG_ITEM','SUPPLIER')", "'CATALOG_ITEM','SUPPLIER','RECIPIENT')"
)
CREATE_AUDIT_TARGET_GUARD = _suppliers.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM supplier s WHERE s.id=NEW.target_id AND "
    "s.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM supplier s WHERE s.id=NEW.target_id AND "
    "s.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'RECIPIENT' AND NOT EXISTS (\n"
    " SELECT 1 FROM recipient p WHERE p.id=NEW.target_id AND "
    "p.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK == _suppliers.AUDIT_TARGET_CHECK
    or CREATE_AUDIT_TARGET_GUARD == _suppliers.CREATE_AUDIT_TARGET_GUARD
):
    raise RuntimeError("recipient audit target rewrite did not apply")

SQL = [
    f"ALTER TABLE `recipient` ADD CONSTRAINT `cya_recipient_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `recipient_event` ADD CONSTRAINT `cya_recipient_evt_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        "ALTER TABLE `recipient_event` ADD CONSTRAINT `cya_recipient_evt_snapshot` CHECK "
        "(json_type(`snapshot`) = 'OBJECT')"
    ),
    (
        "ALTER TABLE `recipient_event` ADD CONSTRAINT `cya_recipient_evt_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    # A linked user account belongs to the recipient's agency.
    _tenant_fk("recipient", "user_id", "user", "cya_recipient_user_org_fk"),
    _tenant_fk(
        "recipient_event", "recipient_id", "recipient", "cya_recipient_evt_recipient_org_fk"
    ),
    _tenant_fk("recipient_event", "actor_user_id", "user", "cya_recipient_evt_actor_org_fk"),
    _tenant_fk(
        "recipient_event", "command_id", "command_receipt", "cya_recipient_evt_command_org_fk"
    ),
    # PROP-4: a non-user entry may later be linked to a user account, once; the link never changes
    # or goes away, and the entry stays in its agency.
    r"""CREATE TRIGGER `cya_recipient_bu` BEFORE UPDATE ON `recipient`
FOR EACH ROW BEGIN
IF NOT (NEW.organization_id <=> OLD.organization_id)
 OR (OLD.user_id IS NOT NULL AND NOT (NEW.user_id <=> OLD.user_id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recipient user link is fixed'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_recipient_bd` BEFORE DELETE ON `recipient` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recipients are never deleted'"
    ),
    r"""CREATE TRIGGER `cya_recipient_evt_bi` BEFORE INSERT ON `recipient_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (
  (NEW.event_type='CREATED' AND r.command_type='RECIPIENT_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='RECIPIENT_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED') AND r.command_type='RECIPIENT_SET_ACTIVE') OR
  (NEW.event_type='LINKED' AND r.command_type='RECIPIENT_LINK_USER')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recipient event receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM recipient_event e
 WHERE e.recipient_id=NEW.recipient_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'recipient event sequence mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_recipient_evt_update` BEFORE UPDATE ON `recipient_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_recipient_evt_delete` BEFORE DELETE ON `recipient_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
]

AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _suppliers.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    "ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK "
    f"({_suppliers.AUDIT_TARGET_CHECK})",
]


def refuse_reverse_with_recipient_rows(apps, schema_editor):
    """Refuse to reverse while recipient rows or RECIPIENT audit targets exist."""
    alias = schema_editor.connection.alias
    for name in ("Recipient", "RecipientEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse the recipient directory while {model._meta.db_table} holds "
                "rows; restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="RECIPIENT").exists():
        raise RuntimeError("cannot remove RECIPIENT audit target while audit events refer to it")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0011_recipients")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_recipient_rows),
    ]
