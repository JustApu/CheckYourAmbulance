"""The inventory module's URLs, included under inventory/ by cya/urls.py (issue #692).

Every name here is marked in cya/inventory/registry.py (URL_NAMES).
"""

from django.urls import path

from cya.inventory import access_views as inventory_access_views
from cya.inventory import activity_views as inventory_activity_views
from cya.inventory import archive_views as inventory_archive_views
from cya.inventory import assignment_views as inventory_assignment_views
from cya.inventory import backdating_views as inventory_backdating_views
from cya.inventory import catalog_views as inventory_catalog_views
from cya.inventory import condition_views as inventory_condition_views
from cya.inventory import confirmation_views as inventory_confirmation_views
from cya.inventory import cost_views as inventory_cost_views
from cya.inventory import count_views as inventory_count_views
from cya.inventory import discrepancy_views as inventory_discrepancy_views
from cya.inventory import disposition_views as inventory_disposition_views
from cya.inventory import entitlement_views as inventory_entitlement_views
from cya.inventory import hold_views as inventory_holds_views
from cya.inventory import home_views as inventory_home_views
from cya.inventory import import_views as inventory_import_views
from cya.inventory import incident_file_views as inventory_incident_file_views
from cya.inventory import incident_views as inventory_incident_views
from cya.inventory import location_management as inventory_location_management
from cya.inventory import property_audit_views as inventory_property_audit_views
from cya.inventory import property_search_views as inventory_property_search_views
from cya.inventory import property_views as inventory_property_views
from cya.inventory import recall_views as inventory_recall_views
from cya.inventory import receipt_type_views as inventory_receipt_type_views
from cya.inventory import receiving_views as inventory_receiving_views
from cya.inventory import recipient_views as inventory_recipient_views
from cya.inventory import recovery_views as inventory_recovery_views
from cya.inventory import report_views as inventory_report_views
from cya.inventory import return_views as inventory_return_views
from cya.inventory import scan_views as inventory_scan_views
from cya.inventory import stock_views as inventory_stock_views
from cya.inventory import supplier_views as inventory_supplier_views
from cya.inventory import threshold_views as inventory_threshold_views
from cya.inventory import transaction_views as inventory_transaction_views
from cya.inventory import transfer_views as inventory_transfer_views
from cya.inventory import withdrawal_views as inventory_withdrawal_views

urlpatterns = [
    path("", inventory_home_views.home, name="inventory-home"),
    path("activity/", inventory_activity_views.activity_list, name="inventory-activity"),
    path(
        "dashboard/save/",
        inventory_home_views.save_dashboard,
        name="inventory-dashboard-save",
    ),
    path("imports/", inventory_import_views.import_page, name="inventory-import"),
    path(
        "imports/templates/",
        inventory_import_views.import_templates,
        name="inventory-import-template",
    ),
    path("exports/", inventory_import_views.export_page, name="inventory-export"),
    path("reports/", inventory_report_views.report_page, name="inventory-reports"),
    path(
        "reports/export/",
        inventory_report_views.report_export,
        name="inventory-report-export",
    ),
    path(
        "reports/save/",
        inventory_report_views.saved_filter_save,
        name="inventory-reports-save",
    ),
    path(
        "reports/remove/",
        inventory_report_views.saved_filter_remove,
        name="inventory-reports-remove",
    ),
    path("access/", inventory_access_views.access, name="inventory-access"),
    path("stock/", inventory_stock_views.stock_list, name="inventory-stock"),
    path("value/", inventory_cost_views.stock_value, name="inventory-value"),
    path("receipts/", inventory_receiving_views.receipt_list, name="inventory-receipts"),
    path(
        "receipts/new/",
        inventory_receiving_views.receipt_new,
        name="inventory-receipt-new",
    ),
    path(
        "receipts/<str:receipt_id>/",
        inventory_receiving_views.receipt_detail,
        name="inventory-receipt",
    ),
    path("counts/", inventory_count_views.count_list, name="inventory-counts"),
    path(
        "counts/new/",
        inventory_count_views.count_new,
        name="inventory-count-new",
    ),
    # Before the count route, which would otherwise take ``spot`` as a count id.
    path(
        "counts/spot/",
        inventory_count_views.spot_new,
        name="inventory-count-spot",
    ),
    path(
        "counts/<str:count_id>/",
        inventory_count_views.count_detail,
        name="inventory-count",
    ),
    path(
        "withdrawals/",
        inventory_withdrawal_views.withdrawal_list,
        name="inventory-withdrawals",
    ),
    path(
        "withdrawals/new/",
        inventory_withdrawal_views.withdrawal_new,
        name="inventory-withdrawal-new",
    ),
    path(
        "withdrawals/<str:withdrawal_id>/",
        inventory_withdrawal_views.withdrawal_detail,
        name="inventory-withdrawal",
    ),
    path(
        "returns/",
        inventory_return_views.return_list,
        name="inventory-returns",
    ),
    path(
        "returns/new/",
        inventory_return_views.return_new,
        name="inventory-return-new",
    ),
    path(
        "returns/<str:return_id>/",
        inventory_return_views.return_detail,
        name="inventory-return",
    ),
    path(
        "destinations/",
        inventory_withdrawal_views.destination_list,
        name="inventory-destinations",
    ),
    path(
        "dispositions/",
        inventory_disposition_views.disposition_list,
        name="inventory-dispositions",
    ),
    path(
        "dispositions/new/",
        inventory_disposition_views.disposition_new,
        name="inventory-disposition-new",
    ),
    path(
        "dispositions/<str:disposition_id>/",
        inventory_disposition_views.disposition_detail,
        name="inventory-disposition",
    ),
    path("holds/", inventory_holds_views.hold_list, name="inventory-holds"),
    path("holds/new/", inventory_holds_views.hold_new, name="inventory-hold-new"),
    path("holds/<str:hold_id>/", inventory_holds_views.hold_detail, name="inventory-hold"),
    path("recall/", inventory_recall_views.recall_trace, name="inventory-recall"),
    path("thresholds/", inventory_threshold_views.threshold_list, name="inventory-thresholds"),
    path(
        "thresholds/new/",
        inventory_threshold_views.threshold_new,
        name="inventory-threshold-new",
    ),
    path(
        "thresholds/<str:threshold_id>/",
        inventory_threshold_views.threshold_detail,
        name="inventory-threshold",
    ),
    path(
        "replenishment/",
        inventory_threshold_views.replenishment,
        name="inventory-replenishment",
    ),
    path(
        "transactions/<str:transaction_id>/",
        inventory_transaction_views.transaction_detail,
        name="inventory-transaction",
    ),
    path(
        "disposition-reasons/",
        inventory_disposition_views.disposition_reason_list,
        name="inventory-disposition-reasons",
    ),
    path(
        "property-conditions/",
        inventory_condition_views.condition_list,
        name="inventory-property-conditions",
    ),
    path("archive/", inventory_archive_views.archive_settings, name="inventory-archive"),
    path(
        "backdating/",
        inventory_backdating_views.backdating_window,
        name="inventory-backdating",
    ),
    path(
        "transfers/",
        inventory_transfer_views.transfer_list,
        name="inventory-transfers",
    ),
    path(
        "transfers/new/",
        inventory_transfer_views.transfer_new,
        name="inventory-transfer-new",
    ),
    path(
        "transfers/<str:transfer_id>/",
        inventory_transfer_views.transfer_detail,
        name="inventory-transfer",
    ),
    path(
        "transfers/<str:transfer_id>/receive/",
        inventory_transfer_views.transfer_receive,
        name="inventory-transfer-receive",
    ),
    path(
        "discrepancies/",
        inventory_discrepancy_views.discrepancy_list,
        name="inventory-discrepancies",
    ),
    path(
        "discrepancies/<str:discrepancy_id>/",
        inventory_discrepancy_views.discrepancy_detail,
        name="inventory-discrepancy",
    ),
    path("catalog/", inventory_catalog_views.catalog_list, name="inventory-catalog"),
    path(
        "catalog/<str:item_id>/",
        inventory_catalog_views.catalog_item,
        name="inventory-catalog-item",
    ),
    path("suppliers/", inventory_supplier_views.supplier_list, name="inventory-suppliers"),
    path(
        "suppliers/<str:supplier_id>/",
        inventory_supplier_views.supplier_detail,
        name="inventory-supplier",
    ),
    path(
        "receipt-types/",
        inventory_receipt_type_views.receipt_type_list,
        name="inventory-receipt-types",
    ),
    path(
        "recipients/",
        inventory_recipient_views.recipient_list,
        name="inventory-recipients",
    ),
    path(
        "recipients/<str:recipient_id>/",
        inventory_recipient_views.recipient_detail,
        name="inventory-recipient",
    ),
    path("property/", inventory_property_views.property_list, name="inventory-property"),
    path(
        "property/search/",
        inventory_property_search_views.property_search,
        name="inventory-property-search",
    ),
    path(
        "property/<str:asset_id>/",
        inventory_property_views.property_detail,
        name="inventory-property-asset",
    ),
    path(
        "recipients/<str:recipient_id>/property/",
        inventory_assignment_views.recipient_property,
        name="inventory-recipient-property",
    ),
    # Property recovery (PROP-9, issue #615).
    path(
        "property-recoveries/",
        inventory_recovery_views.recovery_list,
        name="inventory-recoveries",
    ),
    path(
        "property-recoveries/<str:recovery_id>/",
        inventory_recovery_views.recovery_detail,
        name="inventory-recovery",
    ),
    # Issuance policies and entitlements (PROP-13, issue #618).
    path(
        "eligibility-groups/",
        inventory_entitlement_views.group_list,
        name="inventory-eligibility-groups",
    ),
    path(
        "eligibility-groups/<str:group_id>/",
        inventory_entitlement_views.group_detail,
        name="inventory-eligibility-group",
    ),
    path(
        "issuance-templates/",
        inventory_entitlement_views.template_list,
        name="inventory-issuance-templates",
    ),
    path(
        "issuance-templates/<str:template_id>/",
        inventory_entitlement_views.template_detail,
        name="inventory-issuance-template",
    ),
    path(
        "entitlements/",
        inventory_entitlement_views.entitlement_list,
        name="inventory-entitlements",
    ),
    path(
        "entitlements/<str:recipient_id>/",
        inventory_entitlement_views.recipient_entitlements,
        name="inventory-recipient-entitlements",
    ),
    path("my-sizes/", inventory_entitlement_views.my_sizes, name="inventory-my-sizes"),
    path(
        "assignments/<str:assignment_id>/",
        inventory_assignment_views.assignment_detail,
        name="inventory-assignment",
    ),
    path(
        "my-property/",
        inventory_assignment_views.my_property,
        name="inventory-my-property",
    ),
    path(
        "return-policies/",
        inventory_assignment_views.return_policies,
        name="inventory-return-policies",
    ),
    path(
        "confirmation-policies/",
        inventory_confirmation_views.confirmation_policies,
        name="inventory-confirmation-policies",
    ),
    # Property audits (PROP-10, PROP-11, issue #616); the fixed routes come before the audit
    # route, which would otherwise take ``new`` or ``schedules`` as an audit id.
    path(
        "property-audits/",
        inventory_property_audit_views.audit_list,
        name="inventory-property-audits",
    ),
    path(
        "property-audits/new/",
        inventory_property_audit_views.audit_new,
        name="inventory-property-audit-new",
    ),
    path(
        "property-audits/schedules/",
        inventory_property_audit_views.schedule_list,
        name="inventory-property-audit-schedules",
    ),
    path(
        "property-audits/<str:audit_id>/",
        inventory_property_audit_views.audit_detail,
        name="inventory-property-audit",
    ),
    path("incidents/", inventory_incident_views.incident_list, name="inventory-incidents"),
    # Before the incident route, which would otherwise take ``new`` as an incident id.
    path(
        "incidents/new/",
        inventory_incident_views.incident_new,
        name="inventory-incident-new",
    ),
    path(
        "incidents/<str:incident_id>/",
        inventory_incident_views.incident_detail,
        name="inventory-incident",
    ),
    path(
        "incidents/<str:incident_id>/files/",
        inventory_incident_file_views.incident_file_add,
        name="inventory-incident-files",
    ),
    path(
        "incidents/<str:incident_id>/files/<str:file_id>/",
        inventory_incident_file_views.incident_file,
        name="inventory-incident-file",
    ),
    path(
        "incidents/<str:incident_id>/files/<str:file_id>/remove/",
        inventory_incident_file_views.incident_file_remove,
        name="inventory-incident-file-remove",
    ),
    path(
        "incidents/<str:incident_id>/files/<str:file_id>/purge/",
        inventory_incident_file_views.incident_file_purge,
        name="inventory-incident-file-purge",
    ),
    path("scan/", inventory_scan_views.scan, name="inventory-scan"),
    path("labels/", inventory_scan_views.labels, name="inventory-labels"),
    path("locations/", inventory_location_management.location_management, name="location-manage"),
]
