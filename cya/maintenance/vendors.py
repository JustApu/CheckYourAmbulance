"""Service vendors: suppliers that do maintenance work (SPEC 19.0.0 MVN-1, MAZ-5, issue #809).

The supplier directory is Inventory's. Core reaches it only through the VENDOR_RECORDS hook
(docs/modules.md), which gives names and contact details, and whether someone may manage the directory.
"""

from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.maintenance.rule_pages import _open, _page
from cya.routing.registries import registered_hooks


def service_vendors(organization_id):
    """[{id, active, name, contact_person, email, phone, address, website}], active ones first."""
    return registered_hooks("VENDOR_RECORDS")["service_vendors"](organization_id)


@never_cache
@require_GET
def vendor_list(request, module):
    """For anyone with a permission of the module; the directory itself needs its own (CAT-8)."""
    user, groups, refused = _open(request, module)
    if refused:
        return refused
    context = {
        "title": "Service vendors",
        "top": True,
        "vendors": service_vendors(str(user.organization_id)),
        "can_manage_suppliers": registered_hooks("VENDOR_RECORDS")["may_manage"](user),
    }
    return _page(request, "vendors", module, groups, context, current="vendors")
