"""Pages of the Equipment maintenance module."""

from django.urls import path

from cya.equipment_maintenance import asset_pages, views
from cya.maintenance import rule_pages as pages
from cya.maintenance import vendor_pages
from cya.routing.modules import EQUIPMENT_MAINTENANCE

MODULE = {"module": EQUIPMENT_MAINTENANCE}
SETUP = "equipment-maintenance/setup/"

urlpatterns = [
    path("equipment-maintenance/", views.home, name="equipment-maintenance"),
    path(
        "equipment-maintenance/vendors/",
        vendor_pages.vendor_list,
        MODULE,
        name="equipment-maintenance-vendors",
    ),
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
    path("equipment-maintenance/assets/", asset_pages.asset_list, name="equipment-assets"),
    path("equipment-maintenance/assets/new/", asset_pages.asset_new, name="equipment-asset-new"),
    path(
        "equipment-maintenance/assets/<str:asset_id>/",
        asset_pages.asset_detail,
        name="equipment-asset",
    ),
]
