"""Pages of the Vehicle maintenance module."""

from django.urls import path

from cya.maintenance import rule_pages as pages
from cya.routing.modules import VEHICLE_MAINTENANCE
from cya.vehicle_maintenance import views

MODULE = {"module": VEHICLE_MAINTENANCE}
SETUP = "vehicle-maintenance/setup/"

urlpatterns = [
    path("vehicle-maintenance/", views.home, name="vehicle-maintenance"),
    path("vehicle-maintenance/vehicles/", pages.vehicles, name="vehicle-maintenance-vehicles"),
    path(
        "vehicle-maintenance/vehicles/<uuid:vehicle_id>/",
        pages.vehicle,
        name="vehicle-maintenance-vehicle",
    ),
    path(
        "vehicle-maintenance/vehicles/<uuid:vehicle_id>/rules/new/",
        pages.new_rule,
        name="vehicle-maintenance-rule-new",
    ),
    path("vehicle-maintenance/rules/<uuid:rule_id>/", pages.rule, name="vehicle-maintenance-rule"),
    path(
        "vehicle-maintenance/rules/<uuid:rule_id>/change/",
        pages.change_rule,
        name="vehicle-maintenance-rule-change",
    ),
    path(SETUP, pages.setup, MODULE, name="vehicle-maintenance-setup"),
    path(
        f"{SETUP}templates/new/",
        pages.new_template,
        MODULE,
        name="vehicle-maintenance-template-new",
    ),
    path(
        f"{SETUP}templates/<uuid:template_id>/",
        pages.template,
        MODULE,
        name="vehicle-maintenance-template",
    ),
    path(
        f"{SETUP}templates/<uuid:template_id>/apply/",
        pages.apply_template,
        name="vehicle-maintenance-apply",
    ),
]
