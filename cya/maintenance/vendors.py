"""Service vendors: suppliers that do maintenance work (SPEC 19.0.0 MVN-1, MAZ-5, issue #809).

The supplier directory is Inventory's. Core reaches it only through the VENDOR_RECORDS hook
(docs/modules.md), which gives names and contact details, and whether someone may manage the directory.
"""

from cya.routing.registries import registered_hooks


def service_vendors(organization_id):
    """[{id, active, name, contact_person, email, phone, address, website}], active ones first."""
    return registered_hooks("VENDOR_RECORDS")["service_vendors"](organization_id)


def hold_vendor(organization_id, vendor_id):
    """{active, service_vendor} of a supplier, its row held, or None. Inside a command."""
    return registered_hooks("VENDOR_RECORDS")["hold"](organization_id, vendor_id)


def vendor_names(organization_id, vendor_ids):
    """{id: name} for the suppliers that records name, whatever became of them since (MVN-1)."""
    wanted = {str(vendor_id) for vendor_id in vendor_ids if vendor_id}
    return registered_hooks("VENDOR_RECORDS")["names"](organization_id, wanted) if wanted else {}


def may_manage_suppliers(user):
    """Whether ``user`` may open the supplier directory and change it (CAT-8)."""
    return registered_hooks("VENDOR_RECORDS")["may_manage"](user)
