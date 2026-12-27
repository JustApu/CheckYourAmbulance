"""The page of service vendors in both maintenance modules (SPEC 19.0.0 MVN-1, issue #809)."""

from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.maintenance.rule_pages import _open, _page
from cya.maintenance.vendors import may_manage_suppliers, service_vendors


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
        "can_manage_suppliers": may_manage_suppliers(user),
    }
    return _page(request, "vendors", module, groups, context, current="vendors")
