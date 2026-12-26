"""Vehicle maintenance pages (SPEC 19.0.0 §11)."""

from cya.maintenance.views import module_home
from cya.routing.modules import VEHICLE_MAINTENANCE


def home(request):
    return module_home(request, VEHICLE_MAINTENANCE)
