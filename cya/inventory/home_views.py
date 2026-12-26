"""The Inventory landing page and permission-aware dashboard (issue #603)."""

import logging
import uuid

from django.db import DatabaseError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandDenied, CommandRefused, OutcomeUnknown, RetryLater
from cya.core.audit_transactions import AuditPersistenceFailure
from cya.shell import navigation
from cya.shell.views import deny_section
from tools.command_identity import human_operation_id

logger = logging.getLogger(__name__)

# Inventory's landing-page entries. Each names the context flag that decides whether the user may
# see it; None means the destination is available to everyone who may open Inventory. The pages
# themselves still enforce their own permissions.
INVENTORY_LINKS = (
    (
        "inventory-stock",
        "Stock",
        "View quantities by location, lot and expiration.",
        "can_view_stock",
    ),
    (
        "inventory-receipts",
        "Receiving",
        "Receive deliveries and review posted receipts.",
        "can_receive",
    ),
    (
        "inventory-withdrawals",
        "Withdrawals",
        "Issue stock to a vehicle, kit or other destination.",
        "can_withdraw",
    ),
    (
        "inventory-transfers",
        "Transfers",
        "Move stock between locations and receive deliveries.",
        "can_transfer",
    ),
    (
        "inventory-returns",
        "Returns",
        "Return issued stock and review returned items.",
        "can_return",
    ),
    (
        "inventory-dispositions",
        "Dispositions",
        "Record damaged, expired, lost or otherwise disposed stock.",
        "can_dispose",
    ),
    (
        "inventory-scan",
        "Scan a code",
        "Look up a barcode, QR code or CheckYour label.",
        "can_scan",
    ),
    (
        "inventory-labels",
        "Labels",
        "Create and print labels for items, stock and locations.",
        "can_print_labels",
    ),
    (
        "inventory-counts",
        "Counts",
        "Run spot counts and formal stock-count sessions.",
        "can_count",
    ),
    (
        "inventory-discrepancies",
        "Discrepancies",
        "Review and resolve stock differences and overdraws.",
        "can_view_discrepancies",
    ),
    (
        "inventory-holds",
        "Holds",
        "Place, review and release stock holds and quarantine.",
        "can_hold",
    ),
    (
        "inventory-recall",
        "Recall trace",
        "Trace a lot through receipts, issues, transfers and dispositions.",
        "can_recall",
    ),
    (
        "inventory-thresholds",
        "Thresholds",
        "Set minimum stock levels for locations or the agency.",
        "can_view_thresholds",
    ),
    (
        "inventory-replenishment",
        "Replenishment",
        "Review low-stock suggestions and start a replenishment transfer.",
        "can_view_thresholds",
    ),
    (
        "inventory-value",
        "Stock value",
        "Review stock valuation and cost layers.",
        "can_view_value",
    ),
    (
        "inventory-export",
        "Inventory export",
        "Download the inventory records you may read as CSV or Excel.",
        "can_export",
    ),
    (
        "inventory-reports",
        "Inventory reports",
        "Filter, group, sort and export the inventory records you may read.",
        "can_view_reports",
    ),
    (
        "inventory-property",
        "Property",
        "Manage accountable assets, custody and assignments.",
        "can_use_property",
    ),
    (
        "inventory-property-audits",
        "Property audits",
        "Audit accountable property and reconcile differences.",
        "can_use_property_audits",
    ),
    (
        "inventory-my-property",
        "My property",
        "See property assigned to you and report a problem.",
        None,
    ),
    (
        "inventory-property-search",
        "Find property",
        "See who has an asset or item, and what a person has or had.",
        "can_use_property",
    ),
    (
        "inventory-recoveries",
        "Property recovery",
        "Recover property from people who are leaving.",
        "can_use_property",
    ),
    (
        "inventory-entitlements",
        "Entitlements",
        "See what people should have, and what they are missing.",
        "can_use_property",
    ),
    (
        "inventory-incidents",
        "Property incidents",
        "Review problems you reported and those you manage.",
        None,
    ),
    (
        "inventory-recipients",
        "Recipients",
        "Manage the people and organizations that can receive property.",
        "can_use_directory",
    ),
    (
        "inventory-catalog",
        "Catalog",
        "Manage items, variants, units, barcodes and supplier quotes.",
        "can_use_catalog",
    ),
    (
        "inventory-suppliers",
        "Suppliers",
        "Manage supplier records and catalog relationships.",
        "can_use_catalog",
    ),
    (
        "inventory-receipt-types",
        "Receipt types",
        "Configure the kinds of receipts your agency records.",
        "can_use_catalog",
    ),
    (
        "inventory-return-policies",
        "Return policies",
        "Set when issued property must be returned.",
        "can_use_catalog",
    ),
    (
        "inventory-destinations",
        "Withdrawal destinations",
        "Manage the places stock can be issued to.",
        "can_manage_destinations",
    ),
    (
        "inventory-disposition-reasons",
        "Disposition reasons",
        "Manage the reasons stock can be disposed of.",
        "can_manage_destinations",
    ),
    (
        "inventory-confirmation-policies",
        "Property confirmations",
        "Set which property must be acknowledged, and confirmed again periodically.",
        "can_manage_destinations",
    ),
    (
        "inventory-eligibility-groups",
        "Eligibility groups",
        "Group people by what they may be issued.",
        "can_manage_destinations",
    ),
    (
        "inventory-issuance-templates",
        "Issuance templates",
        "List the property each group should or may have.",
        "can_manage_destinations",
    ),
    (
        "inventory-property-conditions",
        "Property conditions",
        "Manage the condition values used for accountable property.",
        "can_manage_destinations",
    ),
    (
        "inventory-backdating",
        "Backdating window",
        "Set how far back inventory movements may be recorded.",
        "can_manage_destinations",
    ),
    (
        "inventory-archive",
        "Archive and legal holds",
        "Set when finished records leave the lists, and hold records.",
        "can_manage_destinations",
    ),
    (
        "inventory-import",
        "Inventory import",
        "Import catalog, stock and configuration records from a file.",
        "can_import",
    ),
    (
        "inventory-access",
        "Manage Inventory access",
        "Grant inventory permissions to roles and locations.",
        "can_manage_inventory_access",
    ),
    (
        "location-manage",
        "Storage locations",
        "Manage storage locations (create, rename, move, retire, restore).",
        "can_manage_storage_locations",
    ),
)


# Task order follows the stock workflow first, then safety, replenishment, reporting, accountable
# property, and finally the configuration that supports them.
INVENTORY_GROUPS = (
    (
        "movement",
        "Stock and movement",
        "Receive, issue, transfer, return and dispose of stock, and work with labels.",
        (
            "inventory-stock",
            "inventory-receipts",
            "inventory-withdrawals",
            "inventory-transfers",
            "inventory-returns",
            "inventory-dispositions",
            "inventory-scan",
            "inventory-labels",
        ),
    ),
    (
        "control",
        "Stock control and safety",
        "Count stock, resolve differences, and manage holds and recalls.",
        (
            "inventory-counts",
            "inventory-discrepancies",
            "inventory-holds",
            "inventory-recall",
        ),
    ),
    (
        "replenishment",
        "Replenishment",
        "Set stock thresholds and act on replenishment suggestions.",
        ("inventory-thresholds", "inventory-replenishment"),
    ),
    (
        "reporting",
        "Reporting",
        "Review stock value and export inventory records.",
        ("inventory-value", "inventory-reports", "inventory-export"),
    ),
    (
        "property",
        "Accountable property",
        "Track accountable property, custody, audits and recipient assignments.",
        (
            "inventory-property",
            "inventory-property-search",
            "inventory-property-audits",
            "inventory-recoveries",
            "inventory-entitlements",
            "inventory-my-property",
            "inventory-incidents",
            "inventory-recipients",
        ),
    ),
    (
        "administration",
        "Administration",
        "Configure the catalog, stock settings, directories and inventory access.",
        (
            "location-manage",
            "inventory-catalog",
            "inventory-suppliers",
            "inventory-receipt-types",
            "inventory-return-policies",
            "inventory-destinations",
            "inventory-disposition-reasons",
            "inventory-confirmation-policies",
            "inventory-eligibility-groups",
            "inventory-issuance-templates",
            "inventory-property-conditions",
            "inventory-backdating",
            "inventory-archive",
            "inventory-import",
            "inventory-access",
        ),
    ),
)


@never_cache
@require_GET
def home(request):
    """Render the Inventory dashboard without allowing writes through the read route."""
    return _home(request)


@never_cache
@require_POST
def save_dashboard(request):
    """Save the signed-in user's layout through the separately guarded write route."""
    return _home(request)


def _home(request):
    """Render the permission-filtered Inventory dashboard and feature directory."""
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    roles = navigation.roles_for(user)
    if not roles and not navigation.has_custom_inventory_role(user):
        return deny_section(request, user, roles, "VIEW_INVENTORY")
    from cya.inventory.access import current_entries, current_role_ids, resolve_access

    try:
        inventory_roles = current_role_ids(user)
        inventory_entries = current_entries(
            organization_id=user.organization_id, role_ids=inventory_roles
        )
        can_use_catalog = resolve_access(
            role_ids=inventory_roles,
            permission="catalog",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed
        can_use_directory = resolve_access(
            role_ids=inventory_roles,
            permission="directory",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed
        from cya.inventory.cost_views import _financial_locations
        from cya.inventory.receiving import Access
        from cya.inventory.scanning import Viewer
        from cya.inventory.stock import allowed_at_root, viewable_location_ids

        access = Access(user)
        can_manage_access = resolve_access(
            role_ids=inventory_roles,
            permission="manage_access",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed or access.anywhere("manage_access")
        # Stock, holds, recall and discrepancies include retired locations where the user still
        # has history. The operational movement/count/threshold pages only accept an active
        # location (or the agency root), so those links use this narrower permission.
        can_view_stock = bool(viewable_location_ids(user)) or allowed_at_root(user, "view_stock")
        can_view_stock_workflows = access.anywhere("view_stock") or allowed_at_root(
            user, "view_stock"
        )
        can_view_value = bool(_financial_locations(user)) or allowed_at_root(user, "financial_view")
        can_view_discrepancies = can_view_stock
        can_manage_stock = access.anywhere("manage_stock") or allowed_at_root(user, "manage_stock")
        can_start_withdrawal = access.anywhere("withdraw") or allowed_at_root(user, "withdraw")
        can_adjust = access.anywhere("adjust") or allowed_at_root(user, "adjust")
        can_count_workflow = any(
            access.may("manage_stock", location_id) and access.may("view_stock", location_id)
            for location_id in access.active
        )
        viewer = Viewer(user)
        can_scan = viewer.may_scan()
        # Labels have their own narrower page gate: catalog, storage management or stock viewing.
        # A withdraw-only user may scan but cannot open the label page.
        can_print_labels = viewer.catalog or viewer.anywhere(("manage_storage", "view_stock"))
        # Receiving (#587): manage stock or view stock at an active location, or at the agency root.
        can_receive = (
            can_view_stock_workflows
            or access.anywhere("manage_stock")
            or allowed_at_root(user, "manage_stock")
        )
        # Transfers (#591): as receiving, at an active location or at the agency root.
        can_transfer = can_receive
        # Withdrawals (#590): withdraw or view stock at an active location, or at the agency root.
        can_withdraw = (
            can_view_stock_workflows
            or access.anywhere("withdraw")
            or allowed_at_root(user, "withdraw")
        )
        # Returns (#593): with manage stock or view stock at an active location, or at the agency root.
        can_return = can_receive
        # Dispositions (#594): adjust or view stock at an active location, or at the agency root.
        can_dispose = (
            can_view_stock_workflows or access.anywhere("adjust") or allowed_at_root(user, "adjust")
        )
        # Holds and recall (MOV-12) are visible wherever stock is; placing and releasing a hold
        # additionally needs adjust at the hold's scope, checked by the hold pages.
        can_hold = can_view_stock
        can_recall = can_view_stock
        # Custom withdrawal destinations, disposition reasons, property condition values and the
        # backdating window are inventory settings at the agency root (MOV-4, MOV-11, PROP-12,
        # LCR-3).
        can_manage_destinations = resolve_access(
            role_ids=inventory_roles,
            permission="inventory_settings",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed
        # Counts (#598): with view stock at an active location. Counting needs manage stock and
        # view stock at the same location (CNT-1, IAZ-1); manage stock includes view stock (#686)
        # unless view stock is denied there.
        can_count = can_view_stock_workflows
        from cya.inventory.property import Access as PropertyAccess

        property_access = PropertyAccess(user)
        can_use_property = property_access.anywhere("property")
        can_use_property_audits = access.anywhere("property") or property_access.allows(
            "property", None
        )
        # Property audits (#616): due and overdue schedules the user may see, derived on read.
        audits_due = 0
        if can_use_property:
            from cya.inventory.property_audits import visible_schedules

            audits_due = sum(
                1 for row in visible_schedules(user) if row.state in ("due", "overdue")
            )
        from cya.inventory.import_exports import export_kinds
        from cya.inventory.import_views import _may_enter_import

        can_import = _may_enter_import(user)
        can_export = bool(export_kinds(user))
        from cya.inventory.reports import available_reports

        can_view_reports = bool(available_reports(user))

        # Keep this inexpensive. The page performs location-by-location checks; the card
        # can be visible to a manager whose tree is too large for that page to display.
        can_manage_storage_locations = resolve_access(
            role_ids=inventory_roles,
            permission="manage_storage",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed or access.anywhere("manage_storage")
    except (AuthorizationUnavailable, DatabaseError, ValueError):
        can_manage_access = can_use_catalog = can_use_directory = False
        can_view_stock = can_view_value = can_view_discrepancies = can_scan = can_receive = False
        can_use_property = can_use_property_audits = False
        can_view_stock_workflows = False
        can_withdraw = can_manage_destinations = can_count = False
        can_return = can_transfer = can_dispose = False
        can_hold = can_recall = can_print_labels = False
        audits_due = 0
        can_import = can_export = False
        can_view_reports = False
        can_manage_storage_locations = False
        can_manage_stock = can_start_withdrawal = can_adjust = False
        can_count_workflow = False
    permissions = {
        "can_manage_inventory_access": can_manage_access,
        "can_use_catalog": can_use_catalog,
        "can_use_directory": can_use_directory,
        "can_view_stock": can_view_stock,
        "can_view_stock_workflows": can_view_stock_workflows,
        "can_view_value": can_view_value,
        "can_receive": can_receive,
        "can_manage_stock": can_manage_stock,
        "can_start_withdrawal": can_start_withdrawal,
        "can_adjust": can_adjust,
        "can_count_workflow": can_count_workflow,
        "can_withdraw": can_withdraw,
        "can_transfer": can_transfer,
        "can_return": can_return,
        "can_dispose": can_dispose,
        "can_hold": can_hold,
        "can_recall": can_recall,
        "can_view_thresholds": can_view_stock_workflows,
        "can_manage_destinations": can_manage_destinations,
        "can_count": can_count,
        "can_view_discrepancies": can_view_discrepancies,
        "can_scan": can_scan,
        "can_print_labels": can_print_labels,
        "can_use_property": can_use_property,
        "can_use_property_audits": can_use_property_audits,
        "can_import": can_import,
        "can_export": can_export,
        "can_view_reports": can_view_reports,
        "can_manage_storage_locations": can_manage_storage_locations,
    }
    from cya.inventory import dashboard, dashboard_data, dashboard_preferences

    error = None
    status = 200
    submitted_positions = {}
    submitted_hidden = []
    operation_id = str(uuid.uuid4())
    if request.method == "POST":
        try:
            submitted_positions = {
                key: request.POST.get(f"position-{key}", "")
                for key in dashboard.available_widget_keys(permissions)
            }
            submitted_hidden = request.POST.getlist("hidden")
            operation_id = str(human_operation_id(request.POST.get("operation_id", "")))
            result = dashboard_preferences.save_layout(
                organization_id=str(user.organization_id),
                actor_id=str(user.pk),
                permissions=permissions,
                positions=submitted_positions,
                hidden=submitted_hidden,
                context={
                    "operation_id": operation_id,
                    "correlation_id": str(uuid.uuid4()),
                    "request_attempt_id": str(uuid.uuid4()),
                },
            )
            if result.operation_reused:
                error = (
                    "This request ID was already used for different details. "
                    "Your new layout was not saved."
                )
                operation_id = str(uuid.uuid4())
                status = 409
            else:
                return redirect(f"{reverse('inventory-home')}?saved=1")
        except (ValueError, TypeError):
            error = "Choose one unique position for every available widget."
        except (CommandDenied, PermissionError):
            return deny_section(request, user, roles, "SAVE_INVENTORY_DASHBOARD")
        except (
            AuditPersistenceFailure,
            AuthorizationUnavailable,
            DatabaseError,
            OutcomeUnknown,
            RetryLater,
        ):
            logger.error("inventory dashboard preference unavailable")
            error = "Dashboard preferences are temporarily unavailable. Please try again."

    try:
        saved_layout = dashboard_preferences.get_layout(str(user.organization_id), str(user.pk))
    except DatabaseError:
        logger.error("inventory dashboard preference unavailable")
        saved_layout = None
        error = error or (
            "Your saved dashboard could not be loaded. Showing permission-based defaults."
        )
    widgets = dashboard.ordered_widgets(permissions, saved_layout)
    layout_controls = dashboard.layout_controls(permissions, saved_layout)
    quick_actions = dashboard.available_quick_actions(permissions)
    summaries = {}
    summary_unavailable = False
    for widget in widgets:
        try:
            summaries.update(
                dashboard_data.widget_summaries(user, permissions, widget_keys=(widget.key,))
            )
        except (AuthorizationUnavailable, CommandRefused, DatabaseError, ValueError):
            logger.error("inventory dashboard summary unavailable for %s", widget.key)
            summary_unavailable = True
    if summary_unavailable:
        error = error or "Some dashboard summaries are temporarily unavailable."
    widgets = tuple(
        {
            "key": widget.key,
            "label": widget.label,
            "url_name": widget.url_name,
            "url_query": widget.url_query,
            "summary": summaries.get(widget.key),
        }
        for widget in widgets
    )
    links = {
        name: {"url_name": name, "label": label, "description": description}
        for name, label, description, permission in INVENTORY_LINKS
        if permission is None or permissions.get(permission)
    }
    groups = [
        {
            "key": key,
            "label": label,
            "summary": summary,
            "links": [links[name] for name in names if name in links],
        }
        for key, label, summary, names in INVENTORY_GROUPS
    ]
    groups = [group for group in groups if group["links"]]
    if request.method == "POST":
        layout_controls = tuple(
            {
                **control,
                "position": submitted_positions.get(control["widget"].key, control["position"]),
                "hidden": control["widget"].key in submitted_hidden,
            }
            for control in layout_controls
        )
    return render(
        request,
        "inventory/dashboard.html",
        {
            "title": "Inventory",
            "groups": groups,
            "audits_due": audits_due,
            "widgets": widgets,
            "summaries": summaries,
            "layout_controls": layout_controls,
            "quick_actions": quick_actions,
            "operation_id": operation_id,
            "error": error,
            **permissions,
        },
        status=status,
    )
