"""The inventory landing page (moved from cya.shell.views by issue #692)."""

from django.db import DatabaseError
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.accounts.returns import sign_in_redirect
from cya.shell import navigation
from cya.shell.views import deny_section


@never_cache
@require_GET
def home(request):
    """Inventory module landing page; feature screens are added by their own issues."""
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
        can_manage_access = resolve_access(
            role_ids=inventory_roles,
            permission="manage_access",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed or any(
            entry.role_id in inventory_roles
            and entry.permission == "manage_access"
            and entry.effect == "ALLOW"
            and entry.location_id is not None
            for entry in inventory_entries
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

        can_view_stock = bool(viewable_location_ids(user)) or allowed_at_root(user, "view_stock")
        can_view_value = bool(_financial_locations(user)) or allowed_at_root(user, "financial_view")
        # Discrepancies are readable wherever stock is (IAZ-5).
        can_view_discrepancies = can_view_stock
        can_scan = Viewer(user).may_scan()
        # Receiving (#587): with manage stock or view stock somewhere, or at the agency root.
        can_receive = (
            can_view_stock
            or Access(user).anywhere("manage_stock")
            or allowed_at_root(user, "manage_stock")
        )
        # Transfers (#591): as receiving, with manage stock or view stock somewhere, or at the
        # agency root.
        can_transfer = can_receive
        # Withdrawals (#590): with withdraw or view stock somewhere, or at the agency root.
        can_withdraw = (
            can_view_stock or Access(user).anywhere("withdraw") or allowed_at_root(user, "withdraw")
        )
        # Returns (#593): with manage stock or view stock somewhere, or at the agency root.
        can_return = can_receive
        # Dispositions (#594): with adjust or view stock somewhere, or at the agency root.
        can_dispose = (
            can_view_stock or Access(user).anywhere("adjust") or allowed_at_root(user, "adjust")
        )
        # Holds and recall (MOV-12): holds are visible wherever stock is; placing and releasing
        # need adjust at the hold's scope, checked by the hold pages.
        can_hold = can_dispose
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
        # Counts (#598): with view stock somewhere. Counting needs manage stock and view stock
        # at the same location (CNT-1, IAZ-1); manage stock includes view stock (#686) unless
        # view stock is denied there.
        can_count = can_view_stock
        from cya.inventory.property import Access as PropertyAccess

        can_use_property = PropertyAccess(user).anywhere("property")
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
    except (DatabaseError, ValueError):
        can_manage_access = can_use_catalog = can_use_directory = False
        can_view_stock = can_view_value = can_view_discrepancies = can_scan = can_receive = False
        can_use_property = can_withdraw = can_manage_destinations = can_count = False
        can_return = can_transfer = can_dispose = False
        can_hold = can_recall = False
        audits_due = 0
        can_import = can_export = False
    return render(
        request,
        "inventory/home.html",
        {
            "title": "Inventory",
            "can_manage_inventory_access": can_manage_access,
            "can_use_catalog": can_use_catalog,
            "can_use_directory": can_use_directory,
            "can_view_stock": can_view_stock,
            "can_view_value": can_view_value,
            "can_receive": can_receive,
            "can_withdraw": can_withdraw,
            "can_transfer": can_transfer,
            "can_return": can_return,
            "can_dispose": can_dispose,
            "can_hold": can_hold,
            "can_recall": can_recall,
            "can_view_thresholds": can_view_stock,
            "can_manage_destinations": can_manage_destinations,
            "can_count": can_count,
            "can_view_discrepancies": can_view_discrepancies,
            "can_scan": can_scan,
            "can_use_property": can_use_property,
            "audits_due": audits_due,
            "can_import": can_import,
            "can_export": can_export,
        },
    )
