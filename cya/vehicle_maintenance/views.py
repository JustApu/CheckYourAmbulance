"""Vehicle maintenance pages (SPEC 19.0.0 §11). The rest are in cya/maintenance/rule_pages.py."""

from cya.maintenance.rule_pages import due_list


def home(request):
    """What is due (MDUE-7)."""
    return due_list(request)
