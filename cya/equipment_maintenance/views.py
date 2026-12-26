"""Equipment maintenance pages (SPEC 19.0.0 §11)."""

from cya.maintenance.views import module_home
from cya.routing.modules import EQUIPMENT_MAINTENANCE


def home(request):
    return module_home(request, EQUIPMENT_MAINTENANCE)
