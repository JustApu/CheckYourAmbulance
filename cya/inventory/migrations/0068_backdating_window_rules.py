"""Command-bound, append-only backdating window revisions and their audit target (SPEC 10.9
LCR-3, OQ-99; issue #597).

inventory_backdating_window holds one row per revision of an agency's window, written only by the
running ``INVENTORY_BACKDATING_WINDOW_SET`` command whose response names it, with that command's
actor and instant, before its audit row (``cya_inv_backdating_window_bi``). Revisions are
consecutive from 1 per agency, and the hours (0 to 720) and revision are CHECKs from 0067. No row
is ever changed or deleted.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID
ROLES = _withdrawals.ROLES
_append_only = _withdrawals._append_only

# --- Audit target rewrite: the one place to re-anchor at a rebase ---------------------------------
# The audit target CHECK and guard are rewritten from their latest writer, #616's 0066, keeping
# every target it allows. If another migration rewrites them first, point _latest, the KEPT_TARGETS
# addition and the two anchors below at that migration instead.
_latest = importlib.import_module("cya.inventory.migrations.0066_property_audit_rules")
KEPT_TARGETS = (*_latest.KEPT_TARGETS, *_latest.TARGETS)
TARGETS = ("INVENTORY_BACKDATING_WINDOW",)
AUDIT_TARGET_CHECK = _latest.AUDIT_TARGET_CHECK.replace(
    "'PROPERTY_AUDIT','PROPERTY_AUDIT_SCHEDULE')",
    "'PROPERTY_AUDIT','PROPERTY_AUDIT_SCHEDULE','INVENTORY_BACKDATING_WINDOW')",
)
CREATE_AUDIT_TARGET_GUARD = _latest.CREATE_AUDIT_TARGET_GUARD.replace(
    " SELECT 1 FROM property_audit_schedule ps WHERE ps.id=NEW.target_id AND "
    "ps.organization_id=NEW.organization_id)) THEN",
    " SELECT 1 FROM property_audit_schedule ps WHERE ps.id=NEW.target_id AND "
    "ps.organization_id=NEW.organization_id))\n"
    " OR (NEW.target_type = 'INVENTORY_BACKDATING_WINDOW' AND NOT EXISTS (\n"
    " SELECT 1 FROM inventory_backdating_window bw WHERE bw.id=NEW.target_id AND "
    "bw.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count("'INVENTORY_BACKDATING_WINDOW'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count("'INVENTORY_BACKDATING_WINDOW'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in KEPT_TARGETS
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("backdating window audit target rewrite did not apply")
AUDIT_SQL = [
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({AUDIT_TARGET_CHECK})",
    "DROP TRIGGER `cya_audit_attribution_bi`",
    CREATE_AUDIT_TARGET_GUARD,
]
AUDIT_REVERSE_SQL = [
    "DROP TRIGGER `cya_audit_attribution_bi`",
    _latest.CREATE_AUDIT_TARGET_GUARD,
    "ALTER TABLE `audit_event` DROP CONSTRAINT `audit_target`",
    f"ALTER TABLE `audit_event` ADD CONSTRAINT `audit_target` CHECK ({_latest.AUDIT_TARGET_CHECK})",
]
# --- End of the audit target rewrite --------------------------------------------------------------

COMMAND_TYPE = "INVENTORY_BACKDATING_WINDOW_SET"

WINDOW_INSERT_TRIGGER = r"""CREATE TRIGGER `cya_inv_backdating_window_bi`
BEFORE INSERT ON `inventory_backdating_window`
FOR EACH ROW BEGIN
IF NOT EXISTS (
 SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
  AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
  AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_BACKDATING_WINDOW_SET'
  AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.window_id'))=NEW.id
  AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a backdating window is set by its command';
END IF;
IF NEW.revision <> (
 SELECT IFNULL(MAX(w.revision),0)+1 FROM inventory_backdating_window w
  WHERE w.organization_id=NEW.organization_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'backdating window revision mismatch'; END IF;
END"""

SQL = [
    f"ALTER TABLE `inventory_backdating_window` ADD CONSTRAINT `inv_backdating_window_uuid` "
    f"CHECK (cast(`id` as char charset binary) {UUID})",
    f"ALTER TABLE `inventory_backdating_window` ADD CONSTRAINT `inv_backdating_window_roles` "
    f"CHECK {ROLES}",
    "ALTER TABLE `inventory_backdating_window` ADD CONSTRAINT `inv_backdating_window_custom` "
    "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
    "ALTER TABLE `inventory_backdating_window` ADD CONSTRAINT `inv_backdating_window_names` "
    "CHECK (json_type(`actor_custom_role_names_at_time`) = 'ARRAY' AND "
    "json_length(`actor_custom_role_names_at_time`) = json_length(`actor_custom_roles_at_time`))",
    _tenant_fk(
        "inventory_backdating_window", "command_id", "command_receipt", "inv_bdw_command_org_fk"
    ),
    _tenant_fk("inventory_backdating_window", "actor_user_id", "user", "inv_bdw_actor_org_fk"),
    WINDOW_INSERT_TRIGGER,
    *_append_only("inventory_backdating_window", "cya_inv_backdating_window"),
    *AUDIT_SQL,
]
# Reversed as #703 taught for 0053: the composite tenant foreign keys first, then the indexes InnoDB
# made for them (DROP FOREIGN KEY leaves them behind; IF EXISTS where a key reused an index), the
# audit statements, then every trigger and CHECK this migration made, so it can be unapplied and
# applied again.
_TENANT_FKS = [
    (statement.split("`")[1], statement.split("`")[3])
    for statement in SQL
    if " FOREIGN KEY (organization_id," in statement
]
_WINDOW_SQL = [statement for statement in SQL if statement not in AUDIT_SQL]
_CHECKS = [
    (statement.split("`")[1], statement.split("`")[3])
    for statement in _WINDOW_SQL
    if statement.startswith("ALTER TABLE")
    and " ADD CONSTRAINT " in statement
    and " FOREIGN KEY " not in statement
]
_TRIGGERS = [
    statement.split("`")[1] for statement in _WINDOW_SQL if statement.startswith("CREATE TRIGGER")
]
REVERSE_SQL = [
    *(f"ALTER TABLE `{table}` DROP FOREIGN KEY `{name}`" for table, name in _TENANT_FKS),
    *(f"ALTER TABLE `{table}` DROP INDEX IF EXISTS `{name}`" for table, name in _TENANT_FKS),
    *AUDIT_REVERSE_SQL,
    *(f"DROP TRIGGER `{name}`" for name in reversed(_TRIGGERS)),
    *(f"ALTER TABLE `{table}` DROP CONSTRAINT `{name}`" for table, name in reversed(_CHECKS)),
]


def refuse_reverse_with_window_rows(apps, schema_editor):
    """Refuse to drop the window rules while revisions, their audit rows or commands exist."""
    alias = schema_editor.connection.alias
    model = apps.get_model("cya_inventory", "InventoryBackdatingWindow")
    if model._default_manager.using(alias).exists():
        raise RuntimeError(
            "cannot reverse the backdating window while inventory_backdating_window holds rows; "
            "restore a backup or rebuild the database instead"
        )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type=TARGETS[0]).exists():
        raise RuntimeError("cannot reverse the backdating window while audit events refer to it")
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type=COMMAND_TYPE).exists():
        raise RuntimeError("cannot reverse the backdating window while its command receipts exist")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0067_backdating_window")]
    operations = [
        migrations.RunSQL(sql=SQL, reverse_sql=REVERSE_SQL),
        # Last, so a reverse is refused before any rule is dropped.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_window_rows),
    ]
