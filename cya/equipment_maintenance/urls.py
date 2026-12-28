"""Pages of the Equipment maintenance module."""

from django.urls import path

from cya.equipment_maintenance import asset_pages
from cya.maintenance import file_pages, report_pages, vendor_pages, work_pages
from cya.maintenance import rule_pages as pages
from cya.routing.modules import EQUIPMENT_MAINTENANCE

MODULE = {"module": EQUIPMENT_MAINTENANCE}
SETUP = "equipment-maintenance/setup/"

urlpatterns = [
    path("equipment-maintenance/", pages.due_list, MODULE, name="equipment-maintenance"),
    path(
        "equipment-maintenance/reports/",
        report_pages.report_page,
        MODULE,
        name="equipment-maintenance-reports",
    ),
    path(
        "equipment-maintenance/reports/export/",
        report_pages.export,
        MODULE,
        name="equipment-maintenance-report-export",
    ),
    path(
        "equipment-maintenance/assets/<uuid:subject_id>/maintenance/",
        pages.subject,
        MODULE,
        name="equipment-maintenance-asset",
    ),
    path(
        "equipment-maintenance/assets/<uuid:subject_id>/rules/new/",
        pages.new_rule,
        MODULE,
        name="equipment-maintenance-rule-new",
    ),
    path(
        "equipment-maintenance/assets/<uuid:subject_id>/work/new/",
        work_pages.new_work,
        MODULE,
        name="equipment-maintenance-work-new",
    ),
    path(
        "equipment-maintenance/rules/<uuid:rule_id>/",
        pages.rule,
        MODULE,
        name="equipment-maintenance-rule",
    ),
    path(
        "equipment-maintenance/rules/<uuid:rule_id>/change/",
        pages.change_rule,
        MODULE,
        name="equipment-maintenance-rule-change",
    ),
    path(
        "equipment-maintenance/work/",
        work_pages.work_list,
        MODULE,
        name="equipment-maintenance-work-list",
    ),
    path(
        "equipment-maintenance/work/<uuid:work_id>/",
        work_pages.work,
        MODULE,
        name="equipment-maintenance-work",
    ),
    path(
        "equipment-maintenance/work/<uuid:work_id>/correct/",
        work_pages.correct_work,
        MODULE,
        name="equipment-maintenance-work-correct",
    ),
    path(
        "equipment-maintenance/work/<uuid:work_id>/files/",
        file_pages.add_to_work,
        MODULE,
        name="equipment-maintenance-work-files",
    ),
    path(
        "equipment-maintenance/drafts/<uuid:draft_id>/",
        work_pages.draft,
        MODULE,
        name="equipment-maintenance-draft",
    ),
    path(
        "equipment-maintenance/drafts/<uuid:draft_id>/files/",
        file_pages.add_to_draft,
        MODULE,
        name="equipment-maintenance-draft-files",
    ),
    path(
        "equipment-maintenance/files/<uuid:file_id>/",
        file_pages.file,
        MODULE,
        name="equipment-maintenance-file",
    ),
    path(
        "equipment-maintenance/files/<uuid:file_id>/change/",
        file_pages.change_file,
        MODULE,
        name="equipment-maintenance-file-change",
    ),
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
    path(
        f"{SETUP}templates/<uuid:template_id>/apply/",
        pages.apply_template,
        MODULE,
        name="equipment-maintenance-apply",
    ),
    path("equipment-maintenance/assets/", asset_pages.asset_list, name="equipment-assets"),
    path("equipment-maintenance/assets/new/", asset_pages.asset_new, name="equipment-asset-new"),
    path(
        "equipment-maintenance/assets/<str:asset_id>/",
        asset_pages.asset_detail,
        name="equipment-asset",
    ),
]
