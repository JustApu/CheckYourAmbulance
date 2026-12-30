"""The reports of equipment checks (SPEC RPT-12)."""

from django.urls import path

from cya.equipment_maintenance import check_report_pages

urlpatterns = [
    path(
        "equipment-maintenance/check-reports/",
        check_report_pages.report_page,
        name="equipment-maintenance-check-reports",
    ),
    path(
        "equipment-maintenance/check-reports/export/",
        check_report_pages.export,
        name="equipment-maintenance-check-report-export",
    ),
]
