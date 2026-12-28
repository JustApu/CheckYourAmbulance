"""Pages of the Vehicle maintenance module."""

from django.urls import path

from cya.maintenance import file_pages, vendor_pages, work_pages
from cya.maintenance import report_pages
from cya.maintenance import rule_pages as pages
from cya.routing.modules import VEHICLE_MAINTENANCE
from cya.vehicle_maintenance import views

MODULE = {"module": VEHICLE_MAINTENANCE}
SETUP = "vehicle-maintenance/setup/"

urlpatterns = [
    path("vehicle-maintenance/", views.home, name="vehicle-maintenance"),
    path(
        "vehicle-maintenance/reports/",
        report_pages.report_page,
        MODULE,
        name="vehicle-maintenance-reports",
    ),
    path(
        "vehicle-maintenance/reports/export/",
        report_pages.export,
        MODULE,
        name="vehicle-maintenance-report-export",
    ),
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
    path("vehicle-maintenance/work/", work_pages.work_list, name="vehicle-maintenance-work-list"),
    path(
        "vehicle-maintenance/work/<uuid:work_id>/",
        work_pages.work,
        name="vehicle-maintenance-work",
    ),
    path(
        "vehicle-maintenance/work/<uuid:work_id>/correct/",
        work_pages.correct_work,
        name="vehicle-maintenance-work-correct",
    ),
    path(
        "vehicle-maintenance/drafts/<uuid:draft_id>/",
        work_pages.draft,
        name="vehicle-maintenance-draft",
    ),
    path(
        "vehicle-maintenance/work/<uuid:work_id>/files/",
        file_pages.add_to_work,
        name="vehicle-maintenance-work-files",
    ),
    path(
        "vehicle-maintenance/drafts/<uuid:draft_id>/files/",
        file_pages.add_to_draft,
        name="vehicle-maintenance-draft-files",
    ),
    path(
        "vehicle-maintenance/files/<uuid:file_id>/",
        file_pages.file,
        name="vehicle-maintenance-file",
    ),
    path(
        "vehicle-maintenance/files/<uuid:file_id>/change/",
        file_pages.change_file,
        name="vehicle-maintenance-file-change",
    ),
    path(
        "vehicle-maintenance/vehicles/<uuid:vehicle_id>/work/new/",
        work_pages.new_work,
        name="vehicle-maintenance-work-new",
    ),
    path(
        "vehicle-maintenance/vehicles/<uuid:vehicle_id>/readings/",
        work_pages.readings,
        name="vehicle-maintenance-readings",
    ),
    path(
        "vehicle-maintenance/vehicles/<uuid:vehicle_id>/readings/<str:meter>/<uuid:reading_id>/",
        work_pages.reading,
        name="vehicle-maintenance-reading",
    ),
    path(
        "vehicle-maintenance/vendors/",
        vendor_pages.vendor_list,
        MODULE,
        name="vehicle-maintenance-vendors",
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
