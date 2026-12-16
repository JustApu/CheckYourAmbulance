"""Tenant references and append-only rules for cost layers, cost corrections and quoted supplier
prices (SPEC 10.6 CAT-8, 10.7 CST-1 to CST-5, issue #586; MariaDB 11.8)."""

import importlib

from django.db import migrations

_suppliers = importlib.import_module("cya.inventory.migrations.0008_supplier_rules")
_reverse = _suppliers._reverse
_tenant_fk = _suppliers._tenant_fk
UUID = _suppliers.UUID

SQL = [
    *(
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{short}_uuid` CHECK "
        f"(cast(`id` as char charset binary) {UUID})"
        for table, short in (
            ("cost_layer", "cost_layer"),
            ("cost_correction", "cost_corr"),
            ("catalog_supplier_quote", "supplier_quote"),
        )
    ),
    *(
        f"ALTER TABLE `{table}` ADD CONSTRAINT `cya_{short}_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
        for table, short in (("catalog_supplier_quote", "supplier_quote"),)
    ),
    (
        "ALTER TABLE `catalog_supplier_quote` ADD CONSTRAINT `cya_supplier_quote_custom_roles` "
        "CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')"
    ),
    (
        "ALTER TABLE `cost_correction` ADD CONSTRAINT `cya_cost_corr_roles` CHECK "
        "(json_type(`actor_roles_at_time`) = 'ARRAY' and "
        "json_length(`actor_roles_at_time`) <= 6 and "
        'json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER",'
        '"VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))'
    ),
    (
        "ALTER TABLE `cost_correction` ADD CONSTRAINT `cya_cost_corr_custom_roles` CHECK "
        "(json_type(`actor_custom_roles_at_time`) = 'ARRAY')"
    ),
    _tenant_fk("cost_layer", "balance_id", "stock_balance", "cya_cost_layer_balance_org_fk"),
    _tenant_fk("cost_layer", "ledger_line_id", "ledger_line", "cya_cost_layer_line_org_fk"),
    _tenant_fk("cost_layer", "source_layer_id", "cost_layer", "cya_cost_layer_source_org_fk"),
    _tenant_fk("cost_correction", "layer_id", "cost_layer", "cya_cost_corr_layer_org_fk"),
    _tenant_fk("cost_correction", "command_id", "command_receipt", "cya_cost_corr_command_org_fk"),
    _tenant_fk("cost_correction", "actor_user_id", "user", "cya_cost_corr_actor_org_fk"),
    _tenant_fk(
        "catalog_supplier_quote",
        "supplier_item_id",
        "catalog_supplier_item",
        "cya_supplier_quote_link_org_fk",
    ),
    _tenant_fk(
        "catalog_supplier_quote",
        "command_id",
        "command_receipt",
        "cya_supplier_quote_command_org_fk",
    ),
    _tenant_fk(
        "catalog_supplier_quote", "actor_user_id", "user", "cya_supplier_quote_actor_org_fk"
    ),
    # CST-2: a layer belongs to a posted, incoming line of its own stock group, its origin is the
    # line's transaction type, layers are numbered per line and never hold more than the line
    # brought in. A transfer's layer comes from a layer of the same item, variant, lot and expiry
    # at the location the stock came from; an unrecorded layer only arrives by transfer.
    r"""CREATE TRIGGER `cya_cost_layer_bi` BEFORE INSERT ON `cost_layer`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM ledger_line l JOIN ledger_transaction t
  ON t.id=l.ledger_transaction_id
 WHERE l.id=NEW.ledger_line_id AND l.organization_id=NEW.organization_id
 AND l.balance_id=NEW.balance_id AND l.base_quantity > 0
 AND (t.transaction_type=NEW.origin OR (t.transaction_type='TRANSFER'
  AND NEW.origin IN ('TRANSFER','UNRECORDED'))))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cost layer must belong to an incoming line';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(c.sequence),0)+1 FROM cost_layer c
 WHERE c.ledger_line_id=NEW.ledger_line_id)
 OR NEW.quantity + (SELECT COALESCE(SUM(c.quantity),0) FROM cost_layer c
 WHERE c.ledger_line_id=NEW.ledger_line_id)
 > (SELECT l.base_quantity FROM ledger_line l WHERE l.id=NEW.ledger_line_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cost layers exceed their line'; END IF;
IF NEW.source_layer_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM cost_layer s
 JOIN stock_balance sb ON sb.id=s.balance_id
 JOIN stock_balance nb ON nb.id=NEW.balance_id
 JOIN ledger_line l ON l.id=NEW.ledger_line_id
 WHERE s.id=NEW.source_layer_id AND s.organization_id=NEW.organization_id
 AND sb.item_id=nb.item_id AND sb.variant_id <=> nb.variant_id AND sb.lot=nb.lot
 AND sb.expiry <=> nb.expiry AND sb.location_id=l.counterpart_location_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cost layer source mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_cost_layer_update` BEFORE UPDATE ON `cost_layer` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_cost_layer_delete` BEFORE DELETE ON `cost_layer` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    # CST-3, LCR-1: a cost correction comes from its command, by its actor and at its time, is
    # numbered per layer and corrects a layer that carries its own cost (never a transferred one).
    r"""CREATE TRIGGER `cya_cost_corr_bi` BEFORE INSERT ON `cost_correction`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='COST_CORRECT')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cost correction receipt attribution mismatch';
END IF;
IF NOT EXISTS (SELECT 1 FROM cost_layer c WHERE c.id=NEW.layer_id
 AND c.organization_id=NEW.organization_id AND c.origin <> 'TRANSFER')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'only an origin layer cost is corrected';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(c.sequence),0)+1 FROM cost_correction c
 WHERE c.layer_id=NEW.layer_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'cost correction sequence mismatch'; END IF;
END""",
    # CAT-8: a quoted price comes from its command, by its actor and at its time, and is numbered
    # per supplier link; a new quote is a new entry and earlier ones are kept.
    r"""CREATE TRIGGER `cya_supplier_quote_bi` BEFORE INSERT ON `catalog_supplier_quote`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='CATALOG_QUOTE_ADD')
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'quoted price receipt attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(q.sequence),0)+1 FROM catalog_supplier_quote q
 WHERE q.supplier_item_id=NEW.supplier_item_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'quoted price sequence mismatch'; END IF;
END""",
    (
        "CREATE TRIGGER `cya_supplier_quote_update` BEFORE UPDATE ON `catalog_supplier_quote` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_supplier_quote_delete` BEFORE DELETE ON `catalog_supplier_quote` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_cost_corr_update` BEFORE UPDATE ON `cost_correction` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
    (
        "CREATE TRIGGER `cya_cost_corr_delete` BEFORE DELETE ON `cost_correction` "
        "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    ),
]


def refuse_reverse_with_cost_rows(apps, schema_editor):
    """Refuse to reverse while cost layers or corrections exist."""
    alias = schema_editor.connection.alias
    for name in ("CostLayer", "CostCorrection", "SupplierQuote"):
        model = apps.get_model("cya_inventory", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse inventory costs while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0015_costs")]
    operations = [
        *(migrations.RunSQL(sql, reverse_sql=_reverse(sql)) for sql in SQL),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_cost_rows),
    ]
