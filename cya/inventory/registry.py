"""What the inventory module registers with core (issue #692).

Core collects these entries instead of listing inventory's own: the route marks
(cya.routing.modules), the view-as and offboarding marks (cya.view_as.routes), the audit target
types (cya.core.audit_repository), the audit table classification (tools/audit_enforcement.py)
and the test registries that name inventory tables. An inventory feature changes this module, not
the core files. The URL patterns themselves are in cya/inventory/urls.py.

Plain data only: importing this module loads no model and needs no settings, because
tools/audit_enforcement.py imports it outside Django.
"""

from types import MappingProxyType

# Routes ---------------------------------------------------------------------------------------

# The inventory module's routes (SPEC 16.0.0 TEN-7): answered only for an agency that has the
# module (cya.routing.modules.ModuleMiddleware).
ROUTES = frozenset(
    {
        "inventory-home",
        "inventory-activity",
        "inventory-dashboard-save",  # issue #603: POST-only owner preference command
        # Location history is readable as the target user; the management view refuses every
        # mutation under view-as and offboarding through the request effect guard.
        "location-manage",
        "inventory-import",
        "inventory-import-template",
        "inventory-export",
        "inventory-reports",
        "inventory-report-export",
        "inventory-reports-save",
        "inventory-reports-remove",
        "inventory-stock",
        "inventory-value",
        "inventory-receipts",
        "inventory-receipt-new",
        "inventory-receipt",
        "inventory-withdrawals",
        "inventory-withdrawal-new",
        "inventory-withdrawal",
        "inventory-returns",
        "inventory-return-new",
        "inventory-return",
        "inventory-destinations",
        "inventory-dispositions",
        "inventory-disposition-new",
        "inventory-disposition",
        "inventory-disposition-reasons",
        "inventory-holds",
        "inventory-hold-new",
        "inventory-hold",
        "inventory-recall",
        "inventory-transaction",
        "inventory-thresholds",
        "inventory-threshold-new",
        "inventory-threshold",
        "inventory-replenishment",
        "inventory-transfers",
        "inventory-transfer-new",
        "inventory-transfer",
        "inventory-transfer-receive",
        "inventory-counts",
        "inventory-count-new",
        "inventory-count-spot",
        "inventory-count",
        "inventory-discrepancies",
        "inventory-discrepancy",
        "inventory-scan",
        "inventory-labels",
        "inventory-backdating",
        "inventory-archive",
        "inventory-catalog",
        "inventory-catalog-item",
        "inventory-suppliers",
        "inventory-supplier",
        "inventory-receipt-types",
        "inventory-recipients",
        "inventory-recipient",
        "inventory-property",
        "inventory-property-asset",
        "inventory-property-search",
        "inventory-recipient-property",
        "inventory-recoveries",
        "inventory-recovery",
        "inventory-eligibility-groups",
        "inventory-eligibility-group",
        "inventory-issuance-templates",
        "inventory-issuance-template",
        "inventory-entitlements",
        "inventory-recipient-entitlements",
        "inventory-my-sizes",
        "inventory-assignment",
        "inventory-my-property",
        "inventory-return-policies",
        "inventory-confirmation-policies",
        "inventory-property-conditions",
        "inventory-incidents",
        "inventory-incident-new",
        "inventory-incident",
        # Issue #617 part B: an incident's files (PHO-10).
        "inventory-incident-files",
        "inventory-incident-file",
        "inventory-incident-file-remove",
        "inventory-incident-file-purge",
        "inventory-property-audits",
        "inventory-property-audit-new",
        "inventory-property-audit-schedules",
        "inventory-property-audit",
    }
)
# The access page is served from cya/inventory/urls.py but is a core route: core marks it itself
# (cya.routing.modules.CORE_ROUTES), so a module cannot make one of its routes core.
ACCESS_ROUTE = "inventory-access"
# Every URL name cya/inventory/urls.py defines.
URL_NAMES = ROUTES | {ACCESS_ROUTE}

# View-as (SPEC TEN-15, issue #414) and offboarding (TEN-14, issue #335) marks, collected by
# cya.view_as.routes; a URL name listed in neither set is refused there.
VIEW_AS_READABLE = frozenset(
    {
        "inventory-home",
        "location-manage",
        # Imports (SPEC 10.12 IRP-4): the preview page is readable as the target user;
        # confirmation and any write are POSTs refused under view-as by the middleware. The
        # export and template downloads are not view-as-readable: the frame refuses attachments.
        "inventory-import",
        # The catalog (SPEC 10.6, issue #580) is readable as the target user; its writes are
        # POSTs, refused under view-as by the middleware.
        "inventory-catalog",
        "inventory-catalog-item",
        "inventory-suppliers",
        "inventory-supplier",
        "inventory-receipt-types",
        "inventory-recipients",
        "inventory-recipient",
        # Accountable property (SPEC 10.13 PROP-1 to PROP-3, issue #611) shows only the assets whose
        # home location grants the target user property, and costs only with financial view; its
        # changes are POSTs, refused under view-as by the middleware.
        "inventory-property",
        "inventory-property-asset",
        "inventory-property-search",
        # Property assignments (SPEC 10.13 PROP-5, PROP-6, issue #613): an assignment shows only
        # where the target user has property at its asset's home or its quantity's source; My
        # property shows only the target user's own assignments; what a recipient has shows only
        # the assignments the target user may see, values only with financial view there; the
        # return policies need catalog at the agency root, and the confirmation
        # policies (issue #614) inventory settings there. Confirming, assigning, returning, converting,
        # overriding and policy changes are POSTs, refused under view-as by the middleware.
        "inventory-recipient-property",
        "inventory-recoveries",
        "inventory-recovery",
        "inventory-eligibility-groups",
        "inventory-eligibility-group",
        "inventory-issuance-templates",
        "inventory-issuance-template",
        "inventory-entitlements",
        "inventory-recipient-entitlements",
        "inventory-my-sizes",
        "inventory-assignment",
        "inventory-my-property",
        "inventory-return-policies",
        "inventory-confirmation-policies",
        # Property conditions and incidents (SPEC 10.13 PROP-12, OQ-110, issue #617): the condition
        # values need inventory settings at the agency root; the incident list and an incident show
        # only the target user's own reports and assignments, and those whose subject's home grants
        # the target user property; the report form shows only a subject the target user may
        # report on. Changing a value, reporting and resolving are POSTs, refused under view-as by
        # the middleware.
        "inventory-property-conditions",
        "inventory-incidents",
        "inventory-incident-new",
        "inventory-incident",
        # An incident's files (PHO-10, issue #617 part B) are left out: under view-as the
        # incident page lists only who added each file and when, and serves no content.
        # Reports (SPEC 10.12 IRP-3, issue #604) are read-only and filtered by the target
        # user's permissions; exports and saved-definition writes are refused downloads/writes.
        "inventory-reports",
        "inventory-activity",
        # The stock page (SPEC 10.7 LOT-2 to LOT-4, issue #585) is read-only and shows only the
        # locations where the target user may view stock.
        "inventory-stock",
        # Stock value (SPEC 10.7 CST-3, issue #586): readable where the target user has financial
        # view; corrections are POSTs, refused under view-as by the middleware.
        "inventory-value",
        # Receiving (SPEC 10.8 MOV-1, issue #587): the list and a receipt show only what the target
        # user may see, and the new-receipt form is shown only to a target who may receive;
        # saving, posting and discarding are POSTs, refused under view-as by the middleware.
        "inventory-receipts",
        "inventory-receipt-new",
        "inventory-receipt",
        # Withdrawals (SPEC 10.8 MOV-2 to MOV-6, issue #590): the list and a withdrawal show only
        # what the target user may see, and the new-withdrawal form only to a target who may
        # withdraw; the agency's destinations (MOV-4) only to a target with inventory settings at
        # the root. Saving, posting, discarding and destination changes are POSTs, refused under
        # view-as by the middleware. Returns (SPEC 10.8 MOV-9, issue #593) likewise: the list and
        # a return show only what the target user may see, the new-return form only to a target
        # who may return stock somewhere; posting is a POST, refused under view-as.
        "inventory-withdrawals",
        "inventory-withdrawal-new",
        "inventory-withdrawal",
        "inventory-returns",
        "inventory-return-new",
        "inventory-return",
        "inventory-destinations",
        # Dispositions (SPEC 10.8 MOV-3, MOV-11, issue #594): the list and a disposition show only
        # what the target user may see, the new-disposition form only to a target with adjust at an
        # active location, and the reason list only to a target with inventory settings at the
        # root. Saving, posting, discarding and reason changes are POSTs, refused under view-as by
        # the middleware.
        "inventory-dispositions",
        "inventory-disposition-new",
        "inventory-disposition",
        "inventory-disposition-reasons",
        # Holds and recall (SPEC 10.8 MOV-12, issue #595): the hold list, placement form and
        # history show only the holds whose scope the target user may see; release is a POST,
        # refused under view-as. The recall trace is read-only and shows only ledger movements
        # at locations where the target may view stock.
        "inventory-holds",
        "inventory-hold-new",
        "inventory-hold",
        "inventory-recall",
        # A posted transaction (SPEC 10.9 LCR-1, issue #596) shows only when the target user may
        # view stock wherever it moved stock; correcting it is a POST, refused under view-as.
        "inventory-transaction",
        # Thresholds and replenishment (SPEC 10.11 RPL-1 to RPL-3, issue #600): the list and a
        # threshold show only thresholds where the target user may view stock (at the root for an
        # agency threshold), the new-threshold form only to a target who may manage stock
        # somewhere, and the suggestions only what the target may see and act on (IAZ-5). Setting
        # and clearing are POSTs, refused under view-as by the middleware.
        "inventory-thresholds",
        "inventory-threshold-new",
        "inventory-threshold",
        "inventory-replenishment",
        # Transfers (SPEC 10.8 MOV-7, MOV-8, issues #591, #592): the list and a transfer show only
        # what the target user may see, the new-transfer form only to a target with manage stock at
        # an active location, and a receive page only the incoming delivery to a target who
        # manages stock at its destination (OQ-108). Saving, posting, dispatching, discarding,
        # receiving and closing are POSTs, refused under view-as by the middleware.
        "inventory-transfers",
        "inventory-transfer-new",
        "inventory-transfer",
        "inventory-transfer-receive",
        # Counts (SPEC 10.10 CNT-1 to CNT-3, issue #598): the list and a count show only what
        # the target user may view stock at, and the count forms only to a target who may manage
        # stock somewhere. Opening, recording, finishing and cancelling are POSTs, refused under
        # view-as by the middleware.
        "inventory-counts",
        "inventory-count-new",
        "inventory-count-spot",
        "inventory-count",
        # Discrepancies (SPEC 10.10 DSC-1, issue #589): readable where the target user may view
        # stock; their changes are POSTs, refused under view-as by the middleware.
        "inventory-discrepancies",
        "inventory-discrepancy",
        # Scanning and labels (SPEC 10.6 CAT-9, issue #583): looking a code up and issuing a
        # label are POSTs, refused under view-as by the middleware; the pages themselves only
        # show what the target user may see.
        "inventory-scan",
        "inventory-labels",
        # Property audits (issue #616): readable as the target user; every change is a POST,
        # refused under view-as by the middleware.
        "inventory-property-audits",
        "inventory-property-audit-new",
        "inventory-property-audit-schedules",
        "inventory-property-audit",
        # The backdating window (SPEC 10.9 LCR-3, issue #597) shows the window in force and its
        # history only to a target user with inventory settings at the agency root; changing it
        # is a POST, refused under view-as by the middleware.
        "inventory-backdating",
        "inventory-archive",
        ACCESS_ROUTE,
    }
)
# While offboarding, the inventory pages an Administrator could read stay readable, so the agency
# can take its records (the access page is not listed).
READABLE_WHILE_OFFBOARDING = frozenset(
    {
        "inventory-home",
        # Exports remain readable while offboarding so the agency can take its records.
        "inventory-export",
        "inventory-reports",
        "inventory-activity",
        "inventory-report-export",
        "inventory-catalog",
        "inventory-catalog-item",
        "inventory-suppliers",
        "inventory-supplier",
        "inventory-receipt-types",
        "inventory-recipients",
        "inventory-recipient",
        "inventory-property",
        "inventory-property-asset",
        "inventory-property-search",
        "inventory-recipient-property",
        "inventory-recoveries",
        "inventory-recovery",
        "inventory-eligibility-groups",
        "inventory-eligibility-group",
        "inventory-issuance-templates",
        "inventory-issuance-template",
        "inventory-entitlements",
        "inventory-recipient-entitlements",
        "inventory-my-sizes",
        "inventory-assignment",
        "inventory-my-property",
        "inventory-return-policies",
        "inventory-confirmation-policies",
        "inventory-property-conditions",
        "inventory-incidents",
        "inventory-incident-new",
        "inventory-incident",
        # A file's content, as an Administrator takes the agency's records (PHO-10).
        "inventory-incident-file",
        "inventory-stock",
        "inventory-value",
        "inventory-receipts",
        "inventory-receipt-new",
        "inventory-receipt",
        "inventory-withdrawals",
        "inventory-withdrawal-new",
        "inventory-withdrawal",
        "inventory-returns",
        "inventory-return-new",
        "inventory-return",
        "inventory-destinations",
        "inventory-dispositions",
        "inventory-disposition-new",
        "inventory-disposition",
        "inventory-disposition-reasons",
        "inventory-holds",
        "inventory-hold-new",
        "inventory-hold",
        "inventory-recall",
        "inventory-transaction",
        "inventory-thresholds",
        "inventory-threshold-new",
        "inventory-threshold",
        "inventory-replenishment",
        "inventory-transfers",
        "inventory-transfer-new",
        "inventory-transfer",
        "inventory-transfer-receive",
        "inventory-counts",
        "inventory-count-new",
        "inventory-count-spot",
        "inventory-count",
        "inventory-discrepancies",
        "inventory-discrepancy",
        "inventory-scan",
        "inventory-labels",
        "inventory-property-audits",
        "inventory-property-audit-new",
        "inventory-property-audit-schedules",
        "inventory-property-audit",
        "inventory-backdating",
        "inventory-archive",
    }
)

# Audit ----------------------------------------------------------------------------------------

# Audit event target types and the cya.inventory.models class each names. The audit writer
# (cya.core.audit_repository.append_audit) imports the model only for its own target type.
AUDIT_TARGET_MODELS = MappingProxyType(
    {
        "STORAGE_LOCATION": "cya.inventory.models.StorageLocation",
        "CATALOG_ITEM": "cya.inventory.models.CatalogItem",
        "SUPPLIER": "cya.inventory.models.Supplier",
        "RECIPIENT": "cya.inventory.models.Recipient",
        "LEDGER_TRANSACTION": "cya.inventory.models.LedgerTransaction",
        "INVENTORY_RECEIPT": "cya.inventory.models.InventoryReceipt",
        "RECEIPT_TYPE": "cya.inventory.models.ReceiptType",
        "INVENTORY_DISCREPANCY": "cya.inventory.models.InventoryDiscrepancy",
        "SCAN_LABEL": "cya.inventory.models.ScanLabel",
        "PROPERTY_ASSET": "cya.inventory.models.PropertyAsset",
        "INVENTORY_WITHDRAWAL": "cya.inventory.models.InventoryWithdrawal",
        "INVENTORY_DESTINATION": "cya.inventory.models.InventoryDestination",
        "INVENTORY_TRANSFER": "cya.inventory.models.InventoryTransfer",
        "INVENTORY_COUNT": "cya.inventory.models.InventoryCount",
        "INVENTORY_RETURN": "cya.inventory.models.InventoryReturn",
        "INVENTORY_DISPOSITION": "cya.inventory.models.InventoryDisposition",
        "INVENTORY_DISPOSITION_REASON": "cya.inventory.models.InventoryDispositionReason",
        "INSPECTION_ITEM_CATALOG_MAP": "cya.inventory.models.InspectionItemCatalogMap",
        "PROPERTY_ASSIGNMENT": "cya.inventory.models.PropertyAssignment",
        "PROPERTY_RETURN_POLICY": "cya.inventory.models.PropertyReturnPolicy",
        "PROPERTY_CONDITION": "cya.inventory.models.PropertyCondition",
        "PROPERTY_INCIDENT": "cya.inventory.models.PropertyIncident",
        "PROPERTY_INCIDENT_FILE": "cya.inventory.models.PropertyIncidentFile",
        "STOCK_HOLD": "cya.inventory.models.StockHold",
        # A guided correction's CORRECTION transaction (LCR-1, issue #596).
        "LEDGER_CORRECTION": "cya.inventory.models.LedgerTransaction",
        "STOCK_THRESHOLD": "cya.inventory.models.StockThreshold",
        # Property audits and their schedules (PROP-10, PROP-11, issue #616).
        "PROPERTY_AUDIT": "cya.inventory.models.PropertyAudit",
        "PROPERTY_AUDIT_SCHEDULE": "cya.inventory.models.PropertyAuditSchedule",
        "INVENTORY_BACKDATING_WINDOW": "cya.inventory.models.InventoryBackdatingWindow",
        "INVENTORY_ARCHIVE_RULE": "cya.inventory.models.InventoryArchiveRule",
        "ARCHIVE_EVENT": "cya.inventory.models.ArchiveEvent",
        "LEGAL_HOLD": "cya.inventory.models.LegalHold",
        "PROPERTY_CONFIRMATION_POLICY": "cya.inventory.models.PropertyConfirmationPolicy",
        "PROPERTY_RECOVERY": "cya.inventory.models.PropertyRecovery",
        "ELIGIBILITY_GROUP": "cya.inventory.models.EligibilityGroup",
        "ISSUANCE_TEMPLATE": "cya.inventory.models.IssuanceTemplate",
        "ISSUANCE_EXCEPTION": "cya.inventory.models.IssuanceException",
        "SIZE_PREFERENCE": "cya.inventory.models.SizePreference",
    }
)

# Core maintenance accesses shared identity and place through this face; the hooks never return
# Inventory-only custody, responsibility, cost, condition or home-location fields (issue #811).
ASSET_RECORDS = MappingProxyType(
    {
        "contexts": "cya.inventory.facade.asset_record_contexts",
        "subjects": "cya.inventory.facade.asset_subjects",
        "recorded_place": "cya.inventory.facade.asset_recorded_place",
        "status_histories": "cya.inventory.facade.asset_status_histories",
        "status_page": "cya.inventory.facade.asset_status_page",
        "status_until": "cya.inventory.facade.asset_status_until",
        "options": "cya.inventory.facade.asset_record_options",
        "place_history": "cya.inventory.facade.asset_place_history",
        "recorded_places": "cya.inventory.facade.asset_recorded_places",
        "places_at": "cya.inventory.facade.asset_places_at",
        "check_place_labels": "cya.inventory.facade.asset_check_place_labels",
        "inventory_add_options": "cya.inventory.facade.inventory_add_options",
        "equipment_place_options": "cya.inventory.facade.equipment_place_options",
        "duplicate_serial_in_model": "cya.inventory.facade.duplicate_asset_serial_in_model",
        "custody_contexts": "cya.inventory.facade.asset_custody_contexts",
        "create": "cya.inventory.facade.create_equipment_asset",
        "update": "cya.inventory.facade.update_equipment_asset",
        "move": "cya.inventory.facade.move_equipment_asset",
        "set_status": "cya.inventory.facade.set_equipment_asset_status",
        "retire": "cya.inventory.facade.retire_equipment_asset",
        "restore": "cya.inventory.facade.restore_equipment_asset",
        "add_to_inventory": "cya.inventory.facade.add_shared_asset_to_inventory",
    }
)

# The audit classification of inventory's tables (tools/audit_enforcement.py; the A and M rows of
# docs/data-model-contracts.md; the V row for VERSIONED_TABLES). The database guards themselves
# stay migration-owned (cya/inventory/migrations).
APPEND_ONLY_TABLES = frozenset(
    {
        "storage_location_event",  # issue #578: immutable location history (SPEC 10.4 STO-4)
        "inventory_grant",  # issue #579: append-only, effective-dated permission revisions
        "catalog_event",  # issue #580: immutable catalog history (SPEC 10.6 CAT-5)
        "supplier_event",  # issue #582: immutable supplier history (SPEC 10.6 CAT-8)
        "recipient_event",  # issue #612: immutable recipient history (SPEC 10.13 PROP-4)
        # issue #610: inspection item to catalog item mapping revisions (SPEC 10.16 INT-2)
        "inspection_item_catalog_map",
        "ledger_transaction",  # issue #584: posted stock transactions (SPEC 10.7 LED-1)
        "ledger_line",  # issue #584: posted ledger lines (SPEC 10.7 LED-1, LED-2)
        "cost_layer",  # issue #586: acquisition cost layers (SPEC 10.7 CST-2)
        "cost_correction",  # issue #586: audited cost corrections (SPEC 10.7 CST-3)
        "catalog_supplier_quote",  # issue #586: dated quoted prices (SPEC 10.6 CAT-8)
        "scan_label",  # issue #583: label codes, never reassigned (SPEC 10.6 CAT-9)
        "inventory_receipt_event",  # issue #587: receipt history (SPEC 10.8 MOV-1, AUD-1)
        "receipt_type_event",  # issue #668: receipt-type history (SPEC 10.8 MOV-1, AUD-1)
        "inventory_discrepancy_event",  # issue #589: discrepancy history (SPEC 10.10 DSC-1)
        "property_asset_event",  # issue #611: immutable asset history (SPEC 10.13 PROP-2)
        "inventory_withdrawal_event",  # issue #590: withdrawal history (SPEC 10.8 MOV-3, AUD-1)
        "inventory_destination_event",  # issue #590: custom destination history (MOV-4)
        "inventory_count_group",  # issue #598: blind session worklist, fixed at opening (CNT-1)
        "inventory_count_line",  # issue #598: count lines, never edited (SPEC 10.10 CNT-1)
        "inventory_import_record",  # issue #605: imported record keys and targets (IRP-4)
        "inventory_count_event",  # issue #598: count history (SPEC 10.10 CNT-3, AUD-1)
        "inventory_count_reconciliation",  # issue #599: reconciliation runs (SPEC 10.10 CNT-4)
        "inventory_count_line_result",  # issue #599: expected and difference per line (CNT-4)
        "inventory_count_recount_request",  # issue #599: lines marked for recount (CNT-4)
        "inventory_return",  # issue #593: posted return, written once (SPEC 10.8 MOV-9)
        "inventory_return_line",  # issue #593: return lines, written once (MOV-9, LED-2)
        "inventory_return_event",  # issue #593: return history (SPEC 10.8 MOV-9, AUD-1)
        "inventory_transfer_event",  # issue #591: transfer history (SPEC 10.8 MOV-7, AUD-1)
        "inventory_transfer_receipt",  # issue #592: two-stage receipts (SPEC 10.8 MOV-8)
        "inventory_transfer_receipt_line",  # issue #592: what each receipt took in (MOV-8)
        "inventory_transfer_shortfall",  # issue #592: written off when closed short (MOV-8)
        "inventory_disposition_event",  # issue #594: disposition history (MOV-3, AUD-1)
        "inventory_disposition_reason_event",  # issue #594: reason history (MOV-11)
        "property_assignment",  # issue #613: assignments, written once (SPEC 10.13 PROP-5)
        "property_assignment_event",  # issue #613: assignment history (PROP-5, PROP-6, AUD-1)
        "property_condition_event",  # issue #617: condition value history (PROP-12, AUD-1)
        "property_incident_event",  # issue #617: incident history (SPEC 10.13 PROP-12, AUD-1)
        "property_incident_file",  # issue #617: an incident's files, one stored file each (PHO-10)
        "property_incident_file_event",  # issue #617: file removals with a reason (PHO-10)
        "stock_hold",  # issue #595: immutable hold placements (MOV-12)
        "stock_hold_event",  # issue #595: release and disposal history (MOV-12)
        "property_audit_expected",  # issue #616: what an audit expects, fixed at opening
        "property_audit_finding",  # issue #616: audit findings, replaced never edited (PROP-10)
        "property_audit_resolution",  # issue #616: how a finding was reconciled (PROP-11)
        "property_audit_event",  # issue #616: audit history (PROP-10, AUD-1)
        "property_audit_schedule_event",  # issue #616: schedule history (PROP-10, AUD-1)
        "inventory_archive_rule",  # issue #606: archive rule revisions (SPEC 10.12 IRP-5)
        "archive_event",  # issue #606: records archived and restored (IRP-5)
        "legal_hold",  # issue #606: legal holds placed and released (IRP-5)
        "property_acknowledgment",  # issue #614: acknowledgment requests and answers (PROP-7)
        "possession_verification",  # issue #614: periodic possession confirmations (PROP-8)
        "property_recovery",  # issue #615: recoveries started and ended (SPEC 10.13 PROP-9)
        "property_recovery_item",  # issue #615: each line's returns and exceptions (PROP-9)
        "eligibility_membership",  # issue #618: who joined and left a group (PROP-13)
        "issuance_exception",  # issue #618: exceptions granted and revoked (PROP-13)
    }
)
MUTABLE_TABLES = frozenset(
    {
        "inventory_dashboard_preference",  # issue #603: audited per-user dashboard layout
        "storage_location",  # issue #578: audited current location projection (SPEC 10.4 STO-1)
        "catalog_item",  # issue #580: shared catalog items (SPEC 10.6 CAT-1)
        "catalog_variant",  # issue #580: item variants (SPEC 10.6 CAT-2)
        "catalog_barcode",  # issue #580: barcodes, retired never edited (SPEC 10.6 CAT-1, CAT-9)
        "supplier",  # issue #582: shared supplier directory, never deleted (SPEC 10.6 CAT-8)
        "catalog_supplier_item",  # issue #582: an item's suppliers, never deleted (CAT-8)
        "unit_conversion",  # issue #581: packaging units, retired never edited (CAT-6, CAT-7)
        "recipient",  # issue #612: recipient directory, never deleted (SPEC 10.13 PROP-4)
        "stock_balance",  # issue #584: stock-group balance, moved only by ledger lines (LED-3)
        "receipt_type",  # issue #668: agency receipt types, never deleted (SPEC 10.8 MOV-1)
        "inventory_receipt",  # issue #587: receipt header, frozen once posted (SPEC 10.8 MOV-1)
        "inventory_receipt_line",  # issue #587: receipt lines, draft-only changes (MOV-1)
        "inventory_discrepancy",  # issue #589: current discrepancy state (SPEC 10.10 DSC-1)
        "property_asset",  # issue #611: asset record, never deleted (SPEC 10.13 PROP-2, PROP-3)
        "inventory_destination",  # issue #590: custom destinations, never deleted (MOV-4)
        "inventory_withdrawal",  # issue #590: withdrawal header, frozen once posted (MOV-3)
        "inventory_withdrawal_line",  # issue #590: withdrawal lines, draft-only (MOV-3, MOV-6)
        "inventory_withdrawal_pick",  # issue #590: confirmed stock groups (MOV-2)
        "inventory_count",  # issue #598: count header, closed once (SPEC 10.10 CNT-1, CNT-2)
        "inventory_transfer",  # issue #591: transfer header, frozen once posted (MOV-7)
        "inventory_transfer_line",  # issue #591: transfer lines, draft-only (MOV-3)
        "inventory_transfer_pick",  # issue #591: confirmed stock groups (MOV-2)
        "inventory_disposition_reason",  # issue #594: agency disposition reasons (MOV-11)
        "inventory_disposition",  # issue #594: disposition header, frozen once posted
        "inventory_disposition_line",  # issue #594: disposition lines, draft-only
        "inventory_disposition_pick",  # issue #594: confirmed stock groups (MOV-2)
        "property_condition",  # issue #617: agency condition values, never deleted (PROP-12)
        "property_incident",  # issue #617: loss and damage reports, resolved once (PROP-12)
        "property_audit",  # issue #616: audit header, closed once (SPEC 10.13 PROP-10)
        "property_audit_schedule",  # issue #616: recurring audit scopes, stopped never deleted
        "inventory_alert_state",  # issue #602: which stock and audit conditions have been alerted
        "size_preference",  # issue #618: a recipient's current size choices (PROP-13)
        "saved_filter",  # issue #604: saved report definitions, deactivated never deleted
    }
)
# Versioned tables: each change is a new revision row that names its prior one.
VERSIONED_TABLES = frozenset(
    {
        "property_return_policy",  # issue #613: return policies, revised never edited (PROP-6)
        "property_confirmation_policy",  # issue #614: confirmation policies (PROP-7, PROP-8)
        "eligibility_group",  # issue #618: whole versions of a group (PROP-13)
        "issuance_template",  # issue #618: whole versions of a template (PROP-13)
        "issuance_template_line",  # issue #618: a template version's lines (PROP-13)
        "stock_threshold",  # issue #600: threshold identities, never changed (RPL-1, RPL-2)
        "stock_threshold_event",  # issue #600: SET/CLEARED level revisions (RPL-1, AUD-4)
        "inventory_backdating_window",  # issue #597: window revisions (LCR-3, OQ-99)
    }
)

# Tests ----------------------------------------------------------------------------------------

# The inventory tables a test that commits rows empties before its flush, in this order: the
# append-only ones refuse the flush's DELETE, and the others refer to them
# (cya.routing.tests.RoutingAuditCleanup, cya.checklists.tests.support.InventoryAuditCleanup).
TEST_TRUNCATE_TABLES = (
    "size_preference",
    "issuance_exception",
    "issuance_template_line",
    "issuance_template",
    "eligibility_membership",
    "eligibility_group",
    "property_recovery_item",
    "property_recovery",
    "inventory_dashboard_preference",
    "possession_verification",
    "property_acknowledgment",
    "property_confirmation_policy",
    "legal_hold",
    "archive_event",
    "inventory_archive_rule",
    "inventory_alert_state",
    "saved_filter",
    "property_audit_event",
    "property_audit_resolution",
    "property_audit_finding",
    "property_audit_expected",
    "property_audit",
    "property_audit_schedule_event",
    "property_audit_schedule",
    "inspection_item_catalog_map",
    "property_incident_file_event",
    "property_incident_file",
    "property_incident_event",
    "property_incident",
    "property_assignment_event",
    "property_assignment",
    "property_return_policy",
    "inventory_backdating_window",
    "inventory_disposition_event",
    "inventory_disposition_pick",
    "inventory_disposition_line",
    "inventory_disposition",
    "inventory_disposition_reason_event",
    "inventory_disposition_reason",
    "inventory_transfer_receipt_line",
    "inventory_transfer_receipt",
    "inventory_transfer_shortfall",
    "inventory_transfer_event",
    "inventory_transfer_pick",
    "inventory_transfer_line",
    "inventory_transfer",
    "inventory_return_event",
    "inventory_return_line",
    "inventory_return",
    "inventory_withdrawal_event",
    "inventory_withdrawal_pick",
    "inventory_withdrawal_line",
    "inventory_withdrawal",
    "inventory_destination_event",
    "inventory_destination",
    "inventory_count_recount_request",
    "inventory_count_line_result",
    "inventory_count_reconciliation",
    "inventory_count_event",
    "inventory_count_line",
    "inventory_count_group",
    "inventory_count",
    "inventory_receipt_event",
    "inventory_receipt_line",
    "inventory_receipt",
    "receipt_type_event",
    "receipt_type",
    "catalog_supplier_quote",
    "cost_correction",
    "cost_layer",
    "inventory_discrepancy_event",
    "inventory_discrepancy",
    "ledger_line",
    "ledger_transaction",
    "stock_threshold_event",
    "stock_threshold",
    "stock_hold_event",
    "stock_hold",
    "stock_balance",
    "property_asset_event",
    "property_asset",
    "property_condition_event",
    "property_condition",
    "scan_label",
    "recipient_event",
    "recipient",
    "supplier_event",
    "catalog_event",
    "catalog_supplier_item",
    "supplier",
    "catalog_barcode",
    "unit_conversion",
    "catalog_variant",
    "catalog_item",
    "inventory_grant",
)

# Runtime integration hooks. Dotted strings keep this registry importable by stack-neutral tools;
# core resolves them only at the point where the integration is used.
ACTIONS = frozenset({"manage_inventory_catalog_orders", "configure_inventory_expiry_warnings"})
# SPEC IRP-1, NOT-6 (issue #602): inventory and accountable-property events.
NOTIFICATION_EVENTS = frozenset(
    {
        "inventory.discrepancy_opened",
        "inventory.discrepancy_assigned",
        "inventory.count_opened",
        "inventory.count_awaiting_review",
        "inventory.hold_placed",
        "inventory.hold_released",
        "inventory.transfer_dispatched",
        "inventory.transfer_received_short",
        "inventory.asset_assigned",
        "inventory.assignment_returned",
        "inventory.incident_reported",
        "inventory.incident_resolved",
        "inventory.stock_below_minimum",
        "inventory.stock_above_maximum",
        "inventory.expiry_warning",
        "inventory.stock_expired",
        "inventory.property_audit_due",
        "inventory.property_audit_overdue",
        "inventory.property_confirmation_requested",
        "inventory.property_confirmation_reminder",
        "inventory.property_confirmation_missed",
    }
)
COMBINED = {
    "inventory+vehicle_checks": {
        "routes": frozenset({"inspection-item-catalog-map"}),
        "actions": frozenset({"map_inspection_item_catalog_items"}),
    }
}
URLCONFS = (("inventory/", "cya.inventory.urls"), ("", "cya.inventory.combined_urls"))
ORGANIZATION_SEEDERS = (
    "cya.inventory.facade.ensure_default_receipt_types",
    "cya.inventory.facade.ensure_default_disposition_reasons",
    "cya.inventory.facade.ensure_default_conditions",
)
ROUTE_FIXTURES = "cya.inventory.tests.route_fixtures"
SCHEMA_LINKS = (
    # cya.module_links holds the keys and trigger rules between Inventory and Ambulance checks.
    {"from": "full", "target": "cya_inventory", "spec": "SPEC 10.13 accountable property"},
)
ROLE_GUARDS = {
    "removes_last_active_root_access_manager": "cya.inventory.facade.removes_last_active_root_access_manager",
    "current_role_ids": "cya.inventory.facade.current_role_ids",
}
ROLE_BOOTSTRAP = {
    "inventory_access_grant_definition": "cya.inventory.facade.inventory_access_grant_definition",
}
# The navigation of the module's own pages, and its pages in the shared Administration (#789).
WORKSPACE_NAVIGATION = "cya.inventory.facade.workspace_navigation"
ADMINISTRATION_OFFERED = "cya.inventory.facade.offers_administration"
ADMINISTRATION_PAGES = "cya.inventory.facade.administration_groups"
APPS = frozenset({"cya.inventory"})
# SPEC IRP-1, NOT-6, IAZ-5 (issue #602): core asks the owner of an event whether a held row is still
# visible to its recipient before a digest includes it.
NOTIFICATION_VISIBILITY = MappingProxyType({"inventory": "cya.inventory.facade.still_visible"})
# SPEC IRP-1, NOT-6 (issue #602): an inventory digest is sent only while the agency has Inventory
# (INVM-5); its held emails wait meanwhile.
JOBS = frozenset(
    {
        "archive_inventory_records",
        "notify_inventory_conditions",
        "request_property_confirmations",
    }
)

# The supplier directory as both maintenance modules use it (SPEC 19.0.0 MVN-1, issue #809).
VENDOR_RECORDS = MappingProxyType(
    {
        "service_vendors": "cya.inventory.facade.service_vendors",
        "hold": "cya.inventory.facade.hold_vendor",
        "names": "cya.inventory.facade.vendor_names",
        "may_manage": "cya.inventory.facade.may_manage_suppliers",
    }
)
