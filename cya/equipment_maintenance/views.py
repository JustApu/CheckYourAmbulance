"""Equipment maintenance pages (SPEC 19.0.0 §11). The rest are in cya/maintenance/."""

from cya.maintenance.rule_pages import due_list
from cya.routing.modules import EQUIPMENT_MAINTENANCE


def home(request):
    """What is due (MDUE-7)."""
    return due_list(request, EQUIPMENT_MAINTENANCE)
