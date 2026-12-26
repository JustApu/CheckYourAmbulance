"""Pages of the Equipment maintenance module."""

from django.urls import path

from cya.equipment_maintenance import views
from cya.maintenance import rule_pages as pages
from cya.routing.modules import EQUIPMENT_MAINTENANCE

MODULE = {"module": EQUIPMENT_MAINTENANCE}
SETUP = "equipment-maintenance/setup/"

urlpatterns = [
    path("equipment-maintenance/", views.home, name="equipment-maintenance"),
    path(SETUP, pages.setup, MODULE, name="equipment-maintenance-setup"),
    path(
        f"{SETUP}templates/new/",
        pages.new_template,
        MODULE,
        name="equipment-maintenance-template-new",
    ),
    path(
        f"{SETUP}templates/<uuid:template_id>/",
        pages.template,
        MODULE,
        name="equipment-maintenance-template",
    ),
]
