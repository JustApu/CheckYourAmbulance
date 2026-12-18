"""Bulk inventory imports and their per-subsystem attribution (SPEC 10.12 IRP-4, issue #605).

INVENTORY_IMPORT writes many records under one command receipt. Each subsystem's existing
append-only history stays intact; its attribution trigger learns the command's response id list
for that record type, so one command can create several receipts, counts, thresholds, suppliers
or ledger transactions without relaxing actor, tenant, sequence or snapshot checks.
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

_catalog = importlib.import_module("cya.inventory.migrations.0010_unit_rules")
_locations = importlib.import_module("cya.inventory.migrations.0002_database_rules")
_suppliers = importlib.import_module("cya.inventory.migrations.0032_supplier_rules")
_costs = importlib.import_module("cya.inventory.migrations.0018_cost_rules")
_ledger = importlib.import_module("cya.inventory.migrations.0057_ledger_correction_rules")
_receipts = importlib.import_module("cya.inventory.migrations.0029_receipt_cost_author_rules")
_receipt_types = importlib.import_module("cya.inventory.migrations.0027_receipt_type_rules")
_receipt_creator = importlib.import_module("cya.inventory.migrations.0041_document_creator_rules")
_counts = importlib.import_module("cya.inventory.migrations.0034_count_rules")
_reconciliation = importlib.import_module(
    "cya.inventory.migrations.0064_count_reconciliation_rules"
)
_thresholds = importlib.import_module("cya.inventory.migrations.0062_stock_threshold_rules")

UUID = _costs.UUID
_tenant_fk = _costs._tenant_fk


def _running_import(addition):
    """Bind an import exception to its still-running command.

    Native triggers treat a receipt without its success audit row as in flight. Import
    exceptions use the same boundary, so the authority ends when the command commits.
    """
    marker = "FROM command_receipt r"
    start = addition.find(marker)
    if start < 0:
        raise RuntimeError("import exception has no command receipt")
    depth = 0
    for index in range(start, len(addition)):
        if addition[index] == "(":
            depth += 1
        elif addition[index] == ")":
            if depth:
                depth -= 1
                continue
            return (
                addition[:index]
                + " AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id)"
                + addition[index:]
            )
    raise RuntimeError("import exception has no closing command-receipt query")


def _before_signal(trigger, message, addition):
    marker = f"THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = '{message}'"
    if trigger.count(marker) != 1:
        raise RuntimeError(f"expected one {message!r} signal")
    addition = addition.strip()
    if not addition.startswith("OR "):
        raise RuntimeError(f"unexpected exception for {message!r}")
    # The marker's IF is a refusal condition. An import is another way to satisfy the
    # requirement, so it must make that whole condition false, not true.
    addition = _running_import(addition[3:])
    addition = "AND NOT " + addition
    return trigger.replace(marker, addition + "\n" + marker)


CATALOG_EVENT_TRIGGER = _before_signal(
    _catalog.EVENT_TRIGGER,
    "catalog event receipt attribution mismatch",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.catalog_item_ids'),"
    " JSON_QUOTE(NEW.item_id))"
    " AND NEW.event_type IN ('ITEM_CREATED','ITEM_UPDATED','ITEM_DEACTIVATED',"
    "'ITEM_REACTIVATED','VARIANT_CREATED','VARIANT_UPDATED','VARIANT_DEACTIVATED',"
    "'VARIANT_REACTIVATED','BARCODE_ADDED','BARCODE_RETIRED','SOURCE_ADDED',"
    "'SOURCE_UPDATED','SOURCE_DEACTIVATED','SOURCE_REACTIVATED','UNIT_ADDED','UNIT_RETIRED'))",
)

_LOCATION_TRIGGER = next(
    sql for sql in _locations.SQL if sql.startswith("CREATE TRIGGER `cya_storage_evt_insert`")
)
LOCATION_TRIGGER = _before_signal(
    _LOCATION_TRIGGER,
    "storage location event receipt attribution mismatch",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.location_ids'),"
    " JSON_QUOTE(NEW.location_id))"
    " AND NEW.event_type IN ('CREATED','RETIRED','RESTORED'))",
)

SUPPLIER_EVENT_TRIGGER = _before_signal(
    _suppliers.EVENT_TRIGGER,
    "supplier event receipt attribution mismatch",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.supplier_ids'),"
    " JSON_QUOTE(NEW.supplier_id))"
    " AND NEW.event_type IN ('CREATED','UPDATED','DEACTIVATED','REACTIVATED'))",
)

SUPPLIER_INSERT_TRIGGER = _before_signal(
    _suppliers.INSERT_TRIGGER,
    "a new supplier needs its create command",
    " OR (NEW.revision <=> 1 AND NEW.active <=> TRUE AND EXISTS ("
    " SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id"
    " AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.supplier_ids'),"
    " JSON_QUOTE(NEW.id))"
    " AND NOT EXISTS (SELECT 1 FROM supplier_event e WHERE e.command_id=r.id"
    " AND e.supplier_id=NEW.id)))",
)

_QUOTE_TRIGGER = next(
    sql for sql in _costs.SQL if sql.startswith("CREATE TRIGGER `cya_supplier_quote_bi`")
)
QUOTE_TRIGGER = _before_signal(
    _QUOTE_TRIGGER,
    "quoted price receipt attribution mismatch",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.quote_ids'), JSON_QUOTE(NEW.id)))",
)

LEDGER_TRIGGER = _before_signal(
    _reconciliation.LEDGER_TRIGGER,
    "ledger transaction receipt attribution mismatch",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND NEW.transaction_type IN ('RECEIPT','OPENING_BALANCE')"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.transaction_ids'),"
    " JSON_QUOTE(NEW.id)))",
)

RECEIPT_EVENT_TRIGGER = _before_signal(
    _receipts.EVENT_TRIGGER,
    "receipt event receipt attribution mismatch",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.receipt_ids'),"
    " JSON_QUOTE(NEW.receipt_id))"
    " AND NEW.event_type IN ('CREATED','POSTED'))",
)

RECEIPT_INSERT_TRIGGER = _before_signal(
    _receipt_creator.RECEIPT_INSERT_TRIGGER,
    "a new receipt needs its create command",
    " OR (EXISTS (SELECT 1 FROM command_receipt r"
    " WHERE r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.created_by_id"
    " AND r.recorded_at=NEW.created_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.receipt_ids'),"
    " JSON_QUOTE(NEW.id))"
    " AND NOT EXISTS (SELECT 1 FROM inventory_receipt_event e WHERE e.command_id=r.id"
    " AND e.receipt_id=NEW.id)))",
)

_RECEIPT_UPDATE_TRIGGER = _receipt_types.RECEIPT_UPDATE_TRIGGER
RECEIPT_UPDATE_TRIGGER = _RECEIPT_UPDATE_TRIGGER.replace(
    "  AND c.command_type='INVENTORY_RECEIPT_POST'",
    "  AND (c.command_type='INVENTORY_RECEIPT_POST'"
    " OR (c.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(c.response_body,'$.receipt_ids'),"
    " JSON_QUOTE(NEW.id))"
    " AND JSON_UNQUOTE(JSON_EXTRACT(c.response_body,"
    " CONCAT('$.receipt_transactions.\"', NEW.id, '\"')))"
    " = NEW.posted_transaction_id"
    " AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=c.id)))",
)
if RECEIPT_UPDATE_TRIGGER == _RECEIPT_UPDATE_TRIGGER:
    raise RuntimeError("receipt posting update rewrite did not apply")

_COUNT_INSERT_TRIGGER = next(
    sql for sql in _counts.SQL if sql.startswith("CREATE TRIGGER `cya_inv_count_bi`")
)
COUNT_INSERT_TRIGGER = _before_signal(
    _COUNT_INSERT_TRIGGER,
    "a count is opened only by its command",
    " OR (NEW.revision=1 AND EXISTS (SELECT 1 FROM command_receipt r"
    " WHERE r.organization_id=NEW.organization_id"
    " AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'), JSON_QUOTE(NEW.id))"
    " AND r.actor_user_id=NEW.opened_by_id AND r.recorded_at=NEW.opened_at"
    " AND NOT EXISTS (SELECT 1 FROM inventory_count_event e WHERE e.command_id=r.id"
    " AND e.count_id=NEW.id)))",
)

COUNT_UPDATE_TRIGGER = _before_signal(
    _reconciliation.COUNT_UPDATE_TRIGGER,
    "a count changes only by its command",
    " OR (NEW.status='FINISHED' AND EXISTS (SELECT 1 FROM command_receipt r"
    " WHERE r.organization_id=NEW.organization_id"
    " AND r.actor_user_id=NEW.finished_by_id AND r.recorded_at=NEW.finished_at"
    " AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'), JSON_QUOTE(NEW.id))))",
)

COUNT_EVENT_TRIGGER = _before_signal(
    _reconciliation.COUNT_EVENT_TRIGGER,
    "count event attribution mismatch",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'),"
    " JSON_QUOTE(NEW.count_id))"
    " AND NEW.event_type IN ('OPENED','FINISHED'))",
)

_COUNT_LINE_TRIGGER = next(
    sql for sql in _counts.SQL if sql.startswith("CREATE TRIGGER `cya_inv_count_line_bi`")
)
COUNT_LINE_TRIGGER = _before_signal(
    _COUNT_LINE_TRIGGER,
    "a count line is written only by its command",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'),"
    " JSON_QUOTE(NEW.count_id)))",
)
COUNT_LINE_TRIGGER = COUNT_LINE_TRIGGER.replace(
    " AND r.command_type=IF(k='SPOT','INVENTORY_SPOT_COUNT','INVENTORY_COUNT_RECORD'))",
    " AND (r.command_type=IF(k='SPOT','INVENTORY_SPOT_COUNT','INVENTORY_COUNT_RECORD')"
    " OR r.command_type='INVENTORY_IMPORT'))",
)
if COUNT_LINE_TRIGGER == _COUNT_LINE_TRIGGER:
    raise RuntimeError("count line open-state rewrite did not apply")

_COUNT_GROUP_TRIGGER = next(
    sql for sql in _counts.SQL if sql.startswith("CREATE TRIGGER `cya_inv_count_group_bi`")
)
COUNT_GROUP_TRIGGER = _before_signal(
    _COUNT_GROUP_TRIGGER,
    "a count worklist is written only when its session opens",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id"
    " AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.count_ids'),"
    " JSON_QUOTE(NEW.count_id)))",
)

THRESHOLD_INSERT_TRIGGER = _before_signal(
    _thresholds.THRESHOLD_INSERT_TRIGGER,
    "a threshold is created by its command",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.threshold_ids'), JSON_QUOTE(NEW.id)))",
)

THRESHOLD_EVENT_TRIGGER = _before_signal(
    _thresholds.THRESHOLD_EVENT_TRIGGER,
    "a threshold event needs its command",
    " OR EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id"
    " AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id"
    " AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'"
    " AND JSON_CONTAINS(JSON_EXTRACT(r.response_body,'$.threshold_ids'),"
    " JSON_QUOTE(NEW.threshold_id))"
    " AND NEW.event_type IN ('SET','CLEARED'))",
)
THRESHOLD_EVENT_TRIGGER = THRESHOLD_EVENT_TRIGGER.replace(
    "IF EXISTS (SELECT 1 FROM stock_threshold_event e WHERE e.command_id=NEW.command_id)\n"
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'one threshold event per command'; END IF;",
    "IF EXISTS (SELECT 1 FROM stock_threshold_event e WHERE e.command_id=NEW.command_id"
    " AND e.threshold_id=NEW.threshold_id)\n"
    "THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'one threshold event per command'; END IF;",
)
if THRESHOLD_EVENT_TRIGGER == _thresholds.THRESHOLD_EVENT_TRIGGER:
    raise RuntimeError("threshold trigger rewrites did not apply")

TRIGGER_REWRITES = [
    ("cya_catalog_evt_bi", CATALOG_EVENT_TRIGGER),
    ("cya_storage_evt_insert", LOCATION_TRIGGER),
    ("cya_supplier_evt_bi", SUPPLIER_EVENT_TRIGGER),
    ("cya_supplier_bi", SUPPLIER_INSERT_TRIGGER),
    ("cya_supplier_quote_bi", QUOTE_TRIGGER),
    ("cya_ledger_txn_bi", LEDGER_TRIGGER),
    ("cya_inv_receipt_bi", RECEIPT_INSERT_TRIGGER),
    ("cya_inv_receipt_bu", RECEIPT_UPDATE_TRIGGER),
    ("cya_inv_receipt_evt_bi", RECEIPT_EVENT_TRIGGER),
    ("cya_inv_count_bi", COUNT_INSERT_TRIGGER),
    ("cya_inv_count_bu", COUNT_UPDATE_TRIGGER),
    ("cya_inv_count_evt_bi", COUNT_EVENT_TRIGGER),
    ("cya_inv_count_line_bi", COUNT_LINE_TRIGGER),
    ("cya_inv_count_group_bi", COUNT_GROUP_TRIGGER),
    ("cya_stock_threshold_bi", THRESHOLD_INSERT_TRIGGER),
    ("cya_stock_threshold_event_bi", THRESHOLD_EVENT_TRIGGER),
]
PREVIOUS_TRIGGERS = {
    "cya_catalog_evt_bi": _catalog.EVENT_TRIGGER,
    "cya_storage_evt_insert": _LOCATION_TRIGGER,
    "cya_supplier_evt_bi": _suppliers.EVENT_TRIGGER,
    "cya_supplier_bi": _suppliers.INSERT_TRIGGER,
    "cya_supplier_quote_bi": _QUOTE_TRIGGER,
    "cya_ledger_txn_bi": _reconciliation.LEDGER_TRIGGER,
    "cya_inv_receipt_bi": _receipt_creator.RECEIPT_INSERT_TRIGGER,
    "cya_inv_receipt_bu": _RECEIPT_UPDATE_TRIGGER,
    "cya_inv_receipt_evt_bi": _receipts.EVENT_TRIGGER,
    "cya_inv_count_bi": _COUNT_INSERT_TRIGGER,
    "cya_inv_count_bu": _reconciliation.COUNT_UPDATE_TRIGGER,
    "cya_inv_count_evt_bi": _reconciliation.COUNT_EVENT_TRIGGER,
    "cya_inv_count_line_bi": _COUNT_LINE_TRIGGER,
    "cya_inv_count_group_bi": _COUNT_GROUP_TRIGGER,
    "cya_stock_threshold_bi": _thresholds.THRESHOLD_INSERT_TRIGGER,
    "cya_stock_threshold_event_bi": _thresholds.THRESHOLD_EVENT_TRIGGER,
}

IMPORT_RECORD_TRIGGER = r"""CREATE TRIGGER `cya_inv_import_record_bi`
BEFORE INSERT ON `inventory_import_record`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id
 AND r.recorded_at=NEW.recorded_at AND r.command_type='INVENTORY_IMPORT'
 AND NOT EXISTS (SELECT 1 FROM audit_event a WHERE a.command_id=r.id))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'an import record belongs to its import command';
END IF;
END"""

SQL = [
    *(f"DROP TRIGGER `{name}`" for name, _ in TRIGGER_REWRITES),
    *(trigger for _, trigger in TRIGGER_REWRITES),
    *(
        f"ALTER TABLE `inventory_import_record` ADD CONSTRAINT `{name}` CHECK ({check})"
        for name, check in (
            ("inv_import_record_uuid", f"cast(`id` as char charset binary) {UUID}"),
            ("inv_import_record_target_uuid", f"cast(`target_id` as char charset binary) {UUID}"),
            (
                "inv_import_record_txn_uuid",
                "`ledger_transaction_id` IS NULL OR "
                f"cast(`ledger_transaction_id` as char charset binary) {UUID}",
            ),
        )
    ),
    _tenant_fk(
        "inventory_import_record",
        "ledger_transaction_id",
        "ledger_transaction",
        "inv_import_record_txn_org_fk",
    ),
    _tenant_fk(
        "inventory_import_record",
        "command_id",
        "command_receipt",
        "inv_import_record_command_org_fk",
    ),
    _tenant_fk(
        "inventory_import_record",
        "actor_user_id",
        "user",
        "inv_import_record_actor_org_fk",
    ),
    IMPORT_RECORD_TRIGGER,
    "CREATE TRIGGER `cya_inv_import_record_update` BEFORE UPDATE ON `inventory_import_record` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_inv_import_record_delete` BEFORE DELETE ON `inventory_import_record` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
]

REVERSE_SQL = [
    "DROP TRIGGER `cya_inv_import_record_delete`",
    "DROP TRIGGER `cya_inv_import_record_update`",
    "DROP TRIGGER `cya_inv_import_record_bi`",
    "ALTER TABLE `inventory_import_record` DROP FOREIGN KEY `inv_import_record_command_org_fk`",
    "ALTER TABLE `inventory_import_record` DROP FOREIGN KEY `inv_import_record_actor_org_fk`",
    "ALTER TABLE `inventory_import_record` DROP FOREIGN KEY `inv_import_record_txn_org_fk`",
    *(
        f"ALTER TABLE `inventory_import_record` DROP CONSTRAINT `{name}`"
        for name in (
            "inv_import_record_txn_uuid",
            "inv_import_record_target_uuid",
            "inv_import_record_uuid",
        )
    ),
    *(f"DROP TRIGGER `{name}`" for name, _ in reversed(TRIGGER_REWRITES)),
    *(PREVIOUS_TRIGGERS[name] for name, _ in reversed(TRIGGER_REWRITES)),
]


def refuse_reverse_with_import_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    model = apps.get_model("cya_inventory", "InventoryImportRecord")
    if model._default_manager.using(alias).exists():
        raise RuntimeError(
            "cannot reverse inventory imports while inventory_import_record holds rows; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0068_backdating_window_rules")]

    operations = [
        migrations.CreateModel(
            name="InventoryImportRecord",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("kind", models.CharField(max_length=32)),
                ("key", models.TextField()),
                (
                    "key_digest",
                    models.CharField(db_collation="ascii_bin", max_length=64),
                ),
                (
                    "payload_digest",
                    models.CharField(db_collation="ascii_bin", max_length=64),
                ),
                (
                    "public_payload_digest",
                    models.CharField(db_collation="ascii_bin", default="0" * 64, max_length=64),
                ),
                ("target_type", models.CharField(max_length=40)),
                (
                    "target_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("recorded_at", models.DateTimeField()),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "ledger_transaction",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_inventory.ledgertransaction",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={"db_table": "inventory_import_record"},
        ),
        migrations.AddConstraint(
            model_name="inventoryimportrecord",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="inv_import_record_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="inventoryimportrecord",
            constraint=models.UniqueConstraint(
                fields=("organization", "kind", "key_digest"),
                name="inv_import_record_key",
            ),
        ),
        migrations.AddConstraint(
            model_name="inventoryimportrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    kind__in=(
                        "catalog",
                        "variants",
                        "locations",
                        "suppliers",
                        "units",
                        "barcodes",
                        "opening_balances",
                        "thresholds",
                        "receipts",
                        "counts",
                        "supplier_prices",
                    )
                ),
                name="inv_import_record_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="inventoryimportrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(key_digest__regex=r"^[0-9a-f]{64}$"),
                name="inv_import_record_key_digest",
            ),
        ),
        migrations.AddConstraint(
            model_name="inventoryimportrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(payload_digest__regex=r"^[0-9a-f]{64}$"),
                name="inv_import_record_payload",
            ),
        ),
        migrations.AddConstraint(
            model_name="inventoryimportrecord",
            constraint=models.CheckConstraint(
                condition=models.Q(public_payload_digest__regex=r"^[0-9a-f]{64}$"),
                name="inv_import_record_public_payload",
            ),
        ),
        migrations.AddIndex(
            model_name="inventoryimportrecord",
            index=models.Index(
                fields=("organization", "target_type", "target_id"),
                name="inv_import_record_target",
            ),
        ),
        migrations.AddConstraint(
            model_name="inventoryreceiptevent",
            constraint=models.UniqueConstraint(
                fields=("command", "receipt", "event_type"),
                name="inv_receipt_evt_command_receipt",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="inventoryreceiptevent",
            name="inv_receipt_evt_command",
        ),
        migrations.AddConstraint(
            model_name="inventorycountevent",
            constraint=models.UniqueConstraint(
                fields=("command", "count", "event_type"),
                name="inv_count_evt_command_count",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="inventorycountevent",
            name="inv_count_evt_command",
        ),
        migrations.RunSQL(sql=SQL, reverse_sql=REVERSE_SQL),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_import_rows),
    ]
