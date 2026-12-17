"""Tenant references, revision continuity, append-only history bound to its command, and the
INSPECTION_ITEM_CATALOG_MAP audit target for inspection item to catalog item mappings (SPEC 10.16
INT-1, INT-2, AUD-1; issue #610; MariaDB 11.8).

A mapping row is written only by INSPECTION_ITEM_CATALOG_MAP_SET while that command runs, by its
actor at its instant, one row per command. Each series (inspection item, catalog item, variant
key) numbers its revisions from 1, each naming the latest before it, and alternates MAPPED and
UNMAPPED from a first MAPPED revision. A MAPPED revision names stocked catalog stock (an inventory
item that is not individual property) and a variant of that item. Rows are never changed or
deleted.

Renumbering note (#610): first written as placeholder 0036 after 0034_count_rules; renumbered to
0040 after 0039_item_catalog_map, which follows 0038_transfer_rules. The audit rewrite below
starts from 0038_transfer_rules, the latest writer of the audit target CHECK and of
``cya_audit_attribution_bi`` (it added INVENTORY_TRANSFER over 0036_return_rules'
INVENTORY_RETURN), and the kept-target assert lists every target that migration admits.
"""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
# The command-only insert helper (#590).
_withdrawals = importlib.import_module("cya.inventory.migrations.0031_withdrawal_rules")
# The append-only helper and the attribution roles CHECK (#598).
_counts = importlib.import_module("cya.inventory.migrations.0034_count_rules")
# The latest migration that extends the audit target (INVENTORY_TRANSFER, #591).
_audit = importlib.import_module("cya.inventory.migrations.0038_transfer_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
_in_flight = _withdrawals._in_flight
_append_only = _counts._append_only
UUID = _suppliers.UUID
# The CHECK on attribution roles (#611); no later migration through 0038 redefines it.
ROLES = _counts.ROLES

TABLE = "inspection_item_catalog_map"
COMMAND_TYPE = "INSPECTION_ITEM_CATALOG_MAP_SET"
TARGET = "INSPECTION_ITEM_CATALOG_MAP"

KEPT_TARGETS = (
    "CATALOG_ITEM",
    "SUPPLIER",
    "INVENTORY_DISCREPANCY",
    "INVENTORY_RECEIPT",
    "PROPERTY_ASSET",
    "RECEIPT_TYPE",
    "INVENTORY_WITHDRAWAL",
    "INVENTORY_DESTINATION",
    "INVENTORY_COUNT",
    "INVENTORY_RETURN",
    "INVENTORY_TRANSFER",
)

_CHECK_TAIL = "'INVENTORY_RETURN','INVENTORY_TRANSFER')"
_GUARD_TAIL = (
    " SELECT 1 FROM inventory_transfer t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id)) THEN"
)
if (
    _audit.AUDIT_TARGET_CHECK.count(_CHECK_TAIL) != 1
    or _audit.CREATE_AUDIT_TARGET_GUARD.count(_GUARD_TAIL) != 1
):
    raise RuntimeError("inspection item catalog map audit target rewrite did not apply")
AUDIT_TARGET_CHECK = _audit.AUDIT_TARGET_CHECK.replace(
    _CHECK_TAIL,
    f"'INVENTORY_RETURN','INVENTORY_TRANSFER','{TARGET}')",
)
CREATE_AUDIT_TARGET_GUARD = _audit.CREATE_AUDIT_TARGET_GUARD.replace(
    _GUARD_TAIL,
    " SELECT 1 FROM inventory_transfer t WHERE t.id=NEW.target_id AND "
    "t.organization_id=NEW.organization_id))\n"
    f" OR (NEW.target_type = '{TARGET}' AND NOT EXISTS (\n"
    f" SELECT 1 FROM {TABLE} m WHERE m.id=NEW.target_id AND "
    "m.organization_id=NEW.organization_id)) THEN",
)
if (
    AUDIT_TARGET_CHECK.count(f"'{TARGET}'") != 1
    or CREATE_AUDIT_TARGET_GUARD.count(f"'{TARGET}'") != 1
    or any(
        f"'{kept}'" not in text
        for kept in KEPT_TARGETS
        for text in (AUDIT_TARGET_CHECK, CREATE_AUDIT_TARGET_GUARD)
    )
):
    raise RuntimeError("inspection item catalog map audit target rewrite did not apply")

# The same series as NEW: one inspection item, catalog item and variant key in the agency.
_SAME_SERIES = (
    "{alias}.organization_id=NEW.organization_id"
    " AND {alias}.inspection_item_id=NEW.inspection_item_id"
    " AND {alias}.catalog_item_id=NEW.catalog_item_id"
    " AND BINARY {alias}.variant_key=BINARY NEW.variant_key"
)

MAP_TRIGGER = (
    f"""CREATE TRIGGER `cya_item_catalog_map_bi` BEFORE INSERT ON `{TABLE}`
FOR EACH ROW BEGIN
DECLARE expected INT;
DECLARE prior_effect VARCHAR(8);
"""
    # Only while its command runs: a receipt naming this row and holding no row yet.
    + _in_flight(
        "NEW.organization_id",
        "map_id",
        "NEW.id",
        TABLE,
        (COMMAND_TYPE,),
        "a catalog mapping is written only by its command",
    )
    # And by that command's actor at its instant.
    + f"""IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='{COMMAND_TYPE}'
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.map_id'))=NEW.id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog mapping receipt attribution mismatch';
END IF;
IF NEW.catalog_variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.catalog_variant_id AND v.organization_id=NEW.organization_id
 AND v.item_id=NEW.catalog_item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a mapped variant belongs to the catalog item';
END IF;
IF NEW.effect='MAPPED' AND NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.catalog_item_id
 AND i.organization_id=NEW.organization_id AND i.kind='INVENTORY'
 AND i.tracking_mode='CONSUMABLE')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an inspection item maps only to consumable stock';
END IF;
IF NEW.effect='MAPPED' AND (NOT EXISTS (SELECT 1 FROM catalog_item i WHERE i.id=NEW.catalog_item_id
 AND i.active=1) OR (NEW.catalog_variant_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM catalog_variant v
 WHERE v.id=NEW.catalog_variant_id AND v.active=1)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a new mapping names an active catalog item and variant';
END IF;
SELECT COALESCE(MAX(g.revision),0)+1 INTO expected FROM {TABLE} g
 WHERE """
    + _SAME_SERIES.format(alias="g")
    + f""";
IF NEW.revision <> expected
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog mapping revision mismatch'; END IF;
IF NEW.revision=1 AND NEW.prior_map_id IS NOT NULL
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a first catalog mapping has no prior'; END IF;
IF NEW.revision>1 AND NOT EXISTS (SELECT 1 FROM {TABLE} p WHERE p.id=NEW.prior_map_id
 AND p.revision=NEW.revision-1 AND """
    + _SAME_SERIES.format(alias="p")
    + f""")
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'catalog mapping prior revision mismatch';
END IF;
SET prior_effect = (SELECT p.effect FROM {TABLE} p WHERE p.id=NEW.prior_map_id);
IF (NEW.effect='MAPPED' AND NOT (prior_effect IS NULL OR prior_effect='UNMAPPED'))
 OR (NEW.effect='UNMAPPED' AND NOT (prior_effect <=> 'MAPPED'))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a catalog mapping alternates mapped and unmapped';
END IF;
END"""
)

SQL = [
    f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `cya_item_catalog_map_uuid` CHECK "
    f"(cast(`id` as char charset binary) {UUID})",
    (
        f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `cya_item_catalog_map_variant_key` CHECK "
        "((`catalog_variant_id` IS NULL AND `variant_key` = '') OR "
        "(`catalog_variant_id` IS NOT NULL AND `variant_key` = `catalog_variant_id`))"
    ),
    f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `cya_item_catalog_map_roles` CHECK {ROLES}",
    f"ALTER TABLE `{TABLE}` ADD CONSTRAINT `cya_item_catalog_map_custom` "
    "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
    # Tenant references: every reference stays in the agency.
    _tenant_fk(TABLE, "inspection_item_id", "item", "cya_item_catalog_map_item_org_fk"),
    _tenant_fk(TABLE, "catalog_item_id", "catalog_item", "cya_item_catalog_map_cat_org_fk"),
    _tenant_fk(TABLE, "catalog_variant_id", "catalog_variant", "cya_item_catalog_map_var_org_fk"),
    _tenant_fk(TABLE, "actor_user_id", "user", "cya_item_catalog_map_actor_org_fk"),
    _tenant_fk(TABLE, "command_id", "command_receipt", "cya_item_catalog_map_cmd_org_fk"),
    _tenant_fk(TABLE, "prior_map_id", TABLE, "cya_item_catalog_map_prior_org_fk"),
    MAP_TRIGGER,
    *_append_only(TABLE, "cya_item_catalog_map"),
]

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


def refuse_reverse_with_map_rows(apps, schema_editor):
    """Refuse to reverse while mappings, audit events of their target or receipts of their command
    exist: dropping them would orphan the ids that append-only history names."""
    alias = schema_editor.connection.alias
    model = apps.get_model("cya_inventory", "InspectionItemCatalogMap")
    if model._default_manager.using(alias).exists():
        raise RuntimeError(
            f"cannot reverse catalog mappings while {TABLE} holds rows; "
            "restore a backup or rebuild the database instead"
        )
    audit_event = apps.get_model("cya_core", "AuditEvent")
    if audit_event.objects.using(alias).filter(target_type=TARGET).exists():
        raise RuntimeError(
            "cannot reverse catalog mappings while audit events refer to a mapping; "
            "restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type=COMMAND_TYPE).exists():
        raise RuntimeError(
            "cannot reverse catalog mappings while command receipts of their command exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    # Renumbering note (#610): follows 0039_item_catalog_map (placeholder 0035 before the rebase).
    dependencies = [("cya_inventory", "0039_item_catalog_map")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        migrations.RunSQL(sql=AUDIT_SQL, reverse_sql=AUDIT_REVERSE_SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_map_rows),
    ]
