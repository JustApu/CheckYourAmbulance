"""Tenant references, immutable supplier history, no deletion and the SUPPLIER audit target
(SPEC 10.6 CAT-8, issue #582; MariaDB 11.8)."""

import importlib
import re

from django.db import migrations

_previous = importlib.import_module("cya.inventory.migrations.0006_catalog_database_rules")

UUID = "regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"

AUDIT_TARGET_CHECK = _previous.AUDIT_TARGET_CHECK.replace(
    "'CATALOG_ITEM')", "'CATALOG_ITEM','SUPPLIER')"
)
CREATE_AUDIT_TARGET_GUARD = _previous.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM catalog_item c WHERE c.id=NEW.target_id AND "
    "c.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM catalog_item c WHERE c.id=NEW.target_id AND "
    "c.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'SUPPLIER' AND NOT EXISTS (\n"
    " SELECT 1 FROM supplier s WHERE s.id=NEW.target_id AND "
    "s.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK == _previous.AUDIT_TARGET_CHECK
    or CREATE_AUDIT_TARGET_GUARD == _previous.CREATE_AUDIT_TARGET_GUARD
):
    raise RuntimeError("supplier audit target rewrite did not apply")


def _tenant_fk(table, column, target, name):
    return (
        f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` FOREIGN KEY (organization_id,{column}) "
        f"REFERENCES `{target}` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT"
    )


SQL = [
    f"ALTER TABLE `supplier` ADD CONSTRAINT `cya_supplier_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `supplier_event` ADD CONSTRAINT `cya_supplier_evt_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        "ALTER TABLE `supplier_event` ADD CONSTRAINT `cya_supplier_evt_snapshot` CHECK "
        "(json_type(`snapshot`) = 'OBJECT')"
    ),
    (
        "ALTER TABLE `supplier_event` ADD CONSTRAINT `cya_supplier_evt_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    _tenant_fk("supplier_event", "supplier_id", "supplier", "cya_supplier_evt_supplier_org_fk"),
    _tenant_fk("supplier_event", "actor_user_id", "user", "cya_supplier_evt_actor_org_fk"),
    _tenant_fk(
        "supplier_event", "command_id", "command_receipt", "cya_supplier_evt_command_org_fk"
    ),
    (
        "CREATE TRIGGER `cya_supplier_bd` BEFORE DELETE ON `supplier` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'suppliers are never deleted'"
    ),
    r"""CREATE TRIGGER `cya_supplier_evt_bi` BEFORE INSERT ON `supplier_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND (
  (NEW.event_type='CREATED' AND r.command_type='SUPPLIER_CREATE') OR
  (NEW.event_type='UPDATED' AND r.command_type='SUPPLIER_UPDATE') OR
  (NEW.event_type IN ('DEACTIVATED','REACTIVATED') AND r.command_type='SUPPLIER_SET_ACTIVE')))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier event receipt attribution mismatch'; END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM supplier_event e
 WHERE e.supplier_id=NEW.supplier_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'supplier event sequence mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_supplier_evt_update` BEFORE UPDATE ON `supplier_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_supplier_evt_delete` BEFORE DELETE ON `supplier_event` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
]


def _reverse(sql):
    """The statement that removes what ``sql`` adds, so the migration unapplies cleanly."""
    match = re.match(r"ALTER TABLE (`\w+`) ADD CONSTRAINT (`\w+`) (FOREIGN KEY|CHECK)", sql)
    if match:
        table, name, kind = match.groups()
        drop = "FOREIGN KEY" if kind == "FOREIGN KEY" else "CONSTRAINT"
        return f"ALTER TABLE {table} DROP {drop} {name}"
    match = re.match(r"CREATE TRIGGER (`\w+`)", sql)
    if match:
        return f"DROP TRIGGER IF EXISTS {match.group(1)}"
    raise RuntimeError(f"no reverse for migration statement: {sql[:60]}")


AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _previous.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_previous.AUDIT_TARGET_CHECK})",
]


def refuse_reverse_with_supplier_rows(apps, schema_editor):
    """Refuse to reverse while supplier rows or SUPPLIER audit targets exist."""
    alias = schema_editor.connection.alias
    for name in ("Supplier", "SupplierEvent"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse the supplier directory while {model._meta.db_table} holds "
                "rows; restore a backup or rebuild the database instead"
            )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type="SUPPLIER").exists():
        raise RuntimeError("cannot remove SUPPLIER audit target while audit events refer to it")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0007_suppliers")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_supplier_rows),
    ]
