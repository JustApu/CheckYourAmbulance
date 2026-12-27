"""Equipment maintenance pages (SPEC 19.0.0 §11). The rest are in cya/maintenance/rule_pages.py."""

from cya.maintenance.rule_pages import equipment_home


def home(request):
    return equipment_home(request)
