"""Where every Inventory page belongs, and which of them a user is offered (issue #789).

Routine pages belong to one of the workspaces, whose navigation is shown on every Inventory page.
Configuration pages belong to the Administration page. Each link names the flag that decides
whether the user is offered it; None means everyone who may open Inventory. Links are a
convenience only: every page still enforces its own permissions (SPEC 3.2, IAZ-5).
"""

import logging
from collections import namedtuple

from django.db import DatabaseError
from django.urls import reverse

from cya.authorization.backend import AuthorizationUnavailable
from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.receiving import Access

logger = logging.getLogger(__name__)

LINKS = (
    ("inventory-home", "Overview", "See what needs attention.", None),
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
        "inventory-property-search",
        "Find property",
        "See who has an asset or item, and what a person has or had.",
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

Group = namedtuple("Group", "key label summary names")

WORKSPACES = (
    Group("overview", "Overview", "", ("inventory-home",)),
    Group("stock", "Stock", "", ("inventory-stock", "inventory-scan", "inventory-labels")),
    Group(
        "transactions",
        "Transactions",
        "",
        (
            "inventory-receipts",
            "inventory-withdrawals",
            "inventory-transfers",
            "inventory-returns",
            "inventory-dispositions",
        ),
    ),
    Group(
        "control",
        "Stock control",
        "",
        (
            "inventory-counts",
            "inventory-discrepancies",
            "inventory-holds",
            "inventory-recall",
        ),
    ),
    Group(
        "replenishment",
        "Replenishment",
        "",
        ("inventory-replenishment", "inventory-thresholds"),
    ),
    Group(
        "property",
        "Property",
        "",
        (
            "inventory-property",
            "inventory-property-search",
            "inventory-property-audits",
            "inventory-recoveries",
            "inventory-entitlements",
            "inventory-recipients",
            "inventory-my-property",
            "inventory-incidents",
        ),
    ),
    Group(
        "reports",
        "Reports",
        "",
        ("inventory-reports", "inventory-value", "inventory-export"),
    ),
)

ADMINISTRATION = (
    Group(
        "inventory-catalog",
        "Inventory catalog",
        "What your agency stocks and issues, and who supplies it.",
        ("inventory-catalog", "inventory-suppliers"),
    ),
    Group(
        "inventory-settings",
        "Inventory settings",
        "Storage locations and the choices offered when stock moves.",
        (
            "location-manage",
            "inventory-receipt-types",
            "inventory-destinations",
            "inventory-disposition-reasons",
            "inventory-backdating",
        ),
    ),
    Group(
        "inventory-property",
        "Property rules",
        "What people may be issued, and what they must confirm or return.",
        (
            "inventory-eligibility-groups",
            "inventory-issuance-templates",
            "inventory-return-policies",
            "inventory-confirmation-policies",
            "inventory-property-conditions",
        ),
    ),
    Group(
        "inventory-records",
        "Inventory access and records",
        "Who may do what in Inventory, and how records arrive and are kept.",
        ("inventory-access", "inventory-import", "inventory-archive"),
    ),
)

# Pages reached from another page: each is marked under the link it belongs to.
SUBPAGES = {
    "inventory-activity": "inventory-home",
    "inventory-receipt-new": "inventory-receipts",
    "inventory-receipt": "inventory-receipts",
    "inventory-withdrawal-new": "inventory-withdrawals",
    "inventory-withdrawal": "inventory-withdrawals",
    "inventory-transfer-new": "inventory-transfers",
    "inventory-transfer": "inventory-transfers",
    "inventory-transfer-receive": "inventory-transfers",
    "inventory-return-new": "inventory-returns",
    "inventory-return": "inventory-returns",
    "inventory-disposition-new": "inventory-dispositions",
    "inventory-disposition": "inventory-dispositions",
    "inventory-count-new": "inventory-counts",
    "inventory-count-spot": "inventory-counts",
    "inventory-count": "inventory-counts",
    "inventory-discrepancy": "inventory-discrepancies",
    "inventory-hold-new": "inventory-holds",
    "inventory-hold": "inventory-holds",
    "inventory-threshold-new": "inventory-thresholds",
    "inventory-threshold": "inventory-thresholds",
    "inventory-property-asset": "inventory-property",
    "inventory-assignment": "inventory-property",
    "inventory-property-audit-new": "inventory-property-audits",
    "inventory-property-audit-schedules": "inventory-property-audits",
    "inventory-property-audit": "inventory-property-audits",
    "inventory-recovery": "inventory-recoveries",
    "inventory-recipient-entitlements": "inventory-entitlements",
    "inventory-recipient": "inventory-recipients",
    "inventory-recipient-property": "inventory-recipients",
    "inventory-my-sizes": "inventory-my-property",
    "inventory-incident-new": "inventory-incidents",
    "inventory-incident": "inventory-incidents",
    "inventory-dashboard-save": "inventory-home",
    "inventory-reports-save": "inventory-reports",
    "inventory-reports-remove": "inventory-reports",
    "inventory-catalog-item": "inventory-catalog",
    "inventory-supplier": "inventory-suppliers",
    "inventory-eligibility-group": "inventory-eligibility-groups",
    "inventory-issuance-template": "inventory-issuance-templates",
}
# A posted transaction belongs to its workspace, but to no one page of it.
WORKSPACE_PAGES = {"inventory-transaction": "transactions"}
# The configuration behind a routine page, linked from it for people who may change it.
CONFIGURED_BY = {
    "inventory-stock": "inventory-catalog",
    "inventory-receipts": "inventory-receipt-types",
    "inventory-withdrawals": "inventory-destinations",
    "inventory-dispositions": "inventory-disposition-reasons",
    "inventory-property": "inventory-property-conditions",
    "inventory-recoveries": "inventory-return-policies",
    "inventory-entitlements": "inventory-issuance-templates",
}
# These answer with a file or a redirect, so they never show navigation.
NOT_PAGES = frozenset(
    {
        "inventory-import-template",
        "inventory-report-export",
        "inventory-incident-files",
        "inventory-incident-file",
        "inventory-incident-file-remove",
        "inventory-incident-file-purge",
    }
)

_LINKS = {name: (label, description, flag) for name, label, description, flag in LINKS}
_WORKSPACE_OF = {name: group.key for group in WORKSPACES for name in group.names}
_CONFIGURATION = frozenset(name for group in ADMINISTRATION for name in group.names)


# Permissions ----------------------------------------------------------------------------------


def permissions(user):
    """The flags that decide which links, widgets and quick actions ``user`` is offered.

    They come from one read of the user's roles and grants and the agency's locations, because
    every Inventory page shows the navigation. Each follows the gate of the page it leads to.
    """
    access = Access(user)

    def root(permission):
        return resolve_access(
            role_ids=access.roles,
            permission=permission,
            location_path=(None,),
            entries=access.entries,
        ).allowed

    def working(permission):
        """At the agency root or an active location: the gate of the operational pages."""
        return root(permission) or access.anywhere(permission)

    def ever(permission):
        """Also at a retired location, where the user still has history to read."""
        return root(permission) or any(access.may(permission, pk) for pk in access.parents)

    catalog = root("catalog")
    settings = root("inventory_settings")
    history = ever("view_stock")
    stock = working("view_stock")
    manage = working("manage_stock")
    withdraw = working("withdraw")
    adjust = working("adjust")
    storage = working("manage_storage")
    finance = working("financial_view")
    return {
        "can_manage_inventory_access": working("manage_access"),
        "can_use_catalog": catalog,
        "can_use_directory": root("directory"),
        # Stock, holds, recall and discrepancies include retired locations. The movement, count
        # and threshold pages need an active location or the agency root.
        "can_view_stock": history,
        "can_view_stock_workflows": stock,
        "can_view_value": ever("financial_view"),
        "can_receive": stock or manage,
        "can_manage_stock": manage,
        "can_start_withdrawal": withdraw,
        "can_adjust": adjust,
        # Counting needs manage stock and view stock at the same location (CNT-1, IAZ-1).
        "can_count_workflow": any(
            access.may("manage_stock", pk) and access.may("view_stock", pk) for pk in access.active
        ),
        "can_withdraw": stock or withdraw,
        "can_transfer": stock or manage,
        "can_return": stock or manage,
        "can_dispose": stock or adjust,
        "can_hold": history,
        "can_recall": history,
        "can_view_thresholds": stock,
        "can_manage_destinations": settings,
        "can_count": stock,
        "can_view_discrepancies": history,
        "can_scan": catalog
        or history
        or any(ever(name) for name in ("withdraw", "manage_stock", "adjust", "manage_storage")),
        # A withdraw-only user may scan but cannot open the label page.
        "can_print_labels": catalog or history or ever("manage_storage"),
        "can_use_property": ever("property"),
        "can_use_property_audits": working("property"),
        "can_import": catalog
        or root("financial_manage")
        or access.anywhere("manage_storage")
        or access.anywhere("manage_stock"),
        "can_export": catalog or storage or stock or root("financial_view"),
        "can_view_reports": stock or finance or settings or working("property"),
        "can_manage_storage_locations": storage,
    }


# Navigation -----------------------------------------------------------------------------------


def available_links(user):
    """The names of the links offered to ``user``: those both granted and in a subscribed module."""
    from cya.shell.navigation import route_available

    flags = permissions(user)
    return {
        name
        for name, (_label, _description, flag) in _LINKS.items()
        if (flag is None or flags[flag]) and route_available(name)
    }


# The grants that open at least one configuration page.
_CONFIGURING = frozenset(
    {
        "catalog",
        "financial_manage",
        "inventory_settings",
        "manage_access",
        "manage_stock",
        "manage_storage",
    }
)


def offers_administration(user):
    """Whether ``user`` may open any configuration page, for the main navigation of every page.

    Most people hold no such grant, so that is settled from the grants alone.
    """
    entries = current_entries(organization_id=user.organization_id, role_ids=current_role_ids(user))
    if not any(entry.permission in _CONFIGURING and entry.effect == "ALLOW" for entry in entries):
        return False
    return bool(administration_groups(user))


def _link(name):
    label, description, _flag = _LINKS[name]
    return {"url_name": name, "label": label, "description": description}


def workspace_navigation(user, url_name):
    """The navigation of the Inventory page ``url_name``, or None for any other page.

    A configuration page has only a way back to Administration.
    """
    page = SUBPAGES.get(url_name, url_name)
    if page in _CONFIGURATION:
        return {"administration": True}
    current = WORKSPACE_PAGES.get(url_name) or _WORKSPACE_OF.get(page)
    if current is None:
        return None
    try:
        available = available_links(user)
    except (AuthorizationUnavailable, DatabaseError, ValueError) as exc:
        logger.error("Inventory navigation unavailable (%s)", type(exc).__name__)
        return None
    workspaces, pages = [], []
    for group in WORKSPACES:
        names = [name for name in group.names if name in available]
        if not names:
            continue
        here = group.key == current
        workspaces.append(
            {"label": group.label, "url": reverse(names[0]), "current": here, "exact": False}
        )
        if here:
            workspaces[-1]["exact"] = names == [url_name]
            pages = [
                {
                    "label": _LINKS[name][0],
                    "url": reverse(name),
                    "current": name == page,
                    "exact": name == url_name,
                }
                for name in names
            ]
    settings = CONFIGURED_BY.get(page)
    return {
        "label": "Inventory",
        "workspaces": workspaces,
        # One page needs no second row: its workspace already links to it.
        "pages": pages if len(pages) > 1 or settings in available else [],
        "settings": {"label": _LINKS[settings][0], "url": reverse(settings)}
        if settings in available
        else None,
    }


def administration_groups(user):
    """The configuration pages ``user`` may open, as groups of the Administration page."""
    available = available_links(user)
    groups = [
        {
            "key": group.key,
            "label": group.label,
            "summary": group.summary,
            "links": [_link(name) for name in group.names if name in available],
        }
        for group in ADMINISTRATION
    ]
    return [group for group in groups if group["links"]]


__all__ = (
    "ADMINISTRATION",
    "CONFIGURED_BY",
    "LINKS",
    "NOT_PAGES",
    "SUBPAGES",
    "WORKSPACES",
    "WORKSPACE_PAGES",
    "administration_groups",
    "available_links",
    "offers_administration",
    "permissions",
    "workspace_navigation",
)
