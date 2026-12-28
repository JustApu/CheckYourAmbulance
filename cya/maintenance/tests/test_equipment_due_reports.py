"""Equipment-scoped due state and reports (SPEC 19.0.0 §11, M11 Part C)."""

from datetime import UTC, date, datetime
from decimal import Decimal
from unittest.mock import patch

from django.db import DatabaseError, transaction

from cya.maintenance import alerts, assets, reports, rules, work
from cya.maintenance.costs import WorkCosts
from cya.maintenance.due_list import due_items, rule_items
from cya.maintenance.models import MaintenanceAlertEvent
from cya.maintenance.rules import RuleText, Start
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE
from cya.maintenance.tests.test_work import WorkCase
from cya.maintenance.work import WorkText
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    NOTIFICATION_MODULES,
    VEHICLE_MAINTENANCE,
    test_agency_modules,
)
from cya.routing.registries import registered_hooks


class EquipmentDueReportTests(WorkCase):
    def setUp(self):
        super().setUp()
        modules = {INVENTORY, EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE}
        self.enterContext(test_agency_modules(modules))
        self.enterContext(test_agency_modules(modules, agency_id=str(self.org.pk)))
        created = assets.create_equipment_asset(
            values={"asset_tag": "SYN-REPORT-1", "name": "Synthetic monitor"},
            **self.context(self.admin),
        )
        self.asset_id = created.body["asset_id"]
        rule = rules.create_rule(
            asset_id=self.asset_id,
            text=RuleText(name="Annual equipment service", time_amount=1, time_unit="years"),
            start=Start(date(2026, 1, 1)),
            **self.context(self.admin),
        )
        self.rule_id = rule.body["rules"][0]["rule_id"]

    def test_equipment_notification_and_home_hooks_are_registered(self):
        self.assertEqual(
            NOTIFICATION_MODULES[alerts.EQUIPMENT_EVENT],
            EQUIPMENT_MAINTENANCE,
        )
        self.assertTrue(
            callable(registered_hooks("NOTIFICATION_VISIBILITY")[EQUIPMENT_MAINTENANCE])
        )
        self.assertTrue(
            callable(
                registered_hooks("NOTIFICATION_VISIBILITY_BATCH")[EQUIPMENT_MAINTENANCE]
            )
        )
        self.assertTrue(
            callable(registered_hooks("HOME_PANELS")["equipment_maintenance_attention"])
        )

    def test_asset_due_state_uses_calendar_time_and_never_reads_vehicle_meters(self):
        with (
            patch("cya.maintenance.due_list.current_readings", side_effect=AssertionError),
            patch("cya.maintenance.due_list.latest_readings", side_effect=AssertionError),
        ):
            due, rules_for_asset = (
                due_items(
                    self.org,
                    scope=ASSET_SCOPE,
                    at=datetime(2026, 12, 15, 12, tzinfo=UTC),
                ),
                rule_items(self.org, scope=ASSET_SCOPE),
            )

        self.assertEqual(len(due), 1)
        self.assertEqual(
            (due[0].scope, due[0].subject.pk, due[0].state),
            (ASSET_SCOPE, self.asset_id, "due_soon"),
        )
        self.assertEqual([item.version.rule_id for item in rules_for_asset], [self.rule_id])
        vehicles = due_items(self.org, scope=VEHICLE_SCOPE)
        self.assertTrue(vehicles)
        self.assertTrue(all(item.scope == VEHICLE_SCOPE for item in vehicles))
        self.assertNotIn(self.asset_id, {str(item.subject.pk) for item in vehicles})
        self.assertNotIn(self.rule_id, {item.version.rule_id for item in vehicles})

    def test_equipment_due_alert_uses_its_own_event_and_asset_fields(self):
        now = datetime(2026, 12, 15, 12, tzinfo=UTC)
        report = alerts.notify_due_alerts(str(self.org.pk), ASSET_SCOPE, now=now)
        self.assertEqual(report.transitions, 1)
        event = MaintenanceAlertEvent.objects.get(module=EQUIPMENT_MAINTENANCE)
        self.assertEqual((event.subject_kind, str(event.subject_id)), ("asset", self.asset_id))
        from cya.notifications.models import NotificationOutbox

        row = NotificationOutbox.objects.get(
            event_type=alerts.EQUIPMENT_EVENT,
            source_event_id=str(event.pk),
            recipient_user=self.admin,
        )
        self.assertEqual(row.payload["asset_name"], "SYN-REPORT-1 — Synthetic monitor")
        self.assertEqual(row.payload["rule_name"], "Annual equipment service")
        self.assertIn(str(self.rule_id), row.deep_link)
        self.assertTrue(alerts.still_visible(row, self.admin))
        self.assertFalse(
            MaintenanceAlertEvent.objects.filter(module=VEHICLE_MAINTENANCE).exists()
        )

    def test_vehicle_and_equipment_alert_cycles_are_independent(self):
        now = datetime(2026, 12, 15, 12, tzinfo=UTC)
        vehicle = alerts.notify_due_alerts(str(self.org.pk), VEHICLE_SCOPE, now=now)
        equipment = alerts.notify_due_alerts(str(self.org.pk), ASSET_SCOPE, now=now)

        self.assertGreaterEqual(vehicle.transitions, 1)
        self.assertEqual(equipment.transitions, 1)
        self.assertEqual(
            set(MaintenanceAlertEvent.objects.values_list("module", "subject_kind")),
            {(VEHICLE_MAINTENANCE, "vehicle"), (EQUIPMENT_MAINTENANCE, "asset")},
        )

    def test_equipment_resume_baselines_existing_due_state_without_email(self):
        resumed_at = datetime(2026, 12, 14, 12, tzinfo=UTC)
        report = alerts.notify_due_alerts(
            str(self.org.pk),
            ASSET_SCOPE,
            now=datetime(2026, 12, 15, 12, tzinfo=UTC),
            resumed_at=resumed_at,
        )
        event = MaintenanceAlertEvent.objects.get(module=EQUIPMENT_MAINTENANCE)
        from cya.notifications.models import NotificationOutbox

        self.assertEqual((report.baselined, report.transitions, report.notifications), (1, 0, 0))
        self.assertEqual(event.outcome, "BASELINE")
        self.assertFalse(
            NotificationOutbox.objects.filter(source_event_id=str(event.pk)).exists()
        )

    def test_alert_database_rules_reject_mixed_module_and_subject_pairs(self):
        now = datetime(2026, 12, 15, 12, tzinfo=UTC)
        alerts.notify_due_alerts(str(self.org.pk), ASSET_SCOPE, now=now)
        event = MaintenanceAlertEvent.objects.get(module=EQUIPMENT_MAINTENANCE)
        for module, subject_kind in (
            (VEHICLE_MAINTENANCE, "asset"),
            (EQUIPMENT_MAINTENANCE, "vehicle"),
        ):
            with (
                self.subTest(module=module, subject_kind=subject_kind),
                self.assertRaises(DatabaseError),
                transaction.atomic(),
            ):
                MaintenanceAlertEvent.objects.create(
                    organization_id=self.org.pk,
                    module=module,
                    subject_kind=subject_kind,
                    subject_id=self.asset_id,
                    rule_id=self.rule_id,
                    cycle_key=event.cycle_key,
                    stage=event.stage,
                    outcome="SENT",
                    command=event.command,
                    recorded_at=event.recorded_at,
                )
        with self.assertRaises(DatabaseError):
            with transaction.atomic():
                MaintenanceAlertEvent.objects.create(
                    organization_id=self.org.pk,
                    module=VEHICLE_MAINTENANCE,
                    subject_kind="vehicle",
                    subject_id=self.asset_id,
                    rule_id=self.rule_id,
                    cycle_key=event.cycle_key,
                    stage=event.stage,
                    outcome="SENT",
                    command=event.command,
                    recorded_at=event.recorded_at,
                )

    def test_equipment_reports_keep_vehicle_records_out_and_name_the_asset(self):
        due = reports.run_report(self.admin, ASSET_SCOPE, "due")
        rule_rows = reports.run_report(self.admin, ASSET_SCOPE, "rules", {"asset": self.asset_id})
        self.assertEqual(due.columns[0], ("asset", "Asset"))
        self.assertEqual(due.rows[0]["asset"], "SYN-REPORT-1 — Synthetic monitor")
        self.assertEqual(rule_rows.total, 1)
        self.assertEqual(rule_rows.rows[0]["asset"], "SYN-REPORT-1 — Synthetic monitor")
        self.assertEqual(reports.filter_names(ASSET_SCOPE, "work")[0], "asset")
        with self.assertRaises(reports.ReportError):
            reports.run_report(self.admin, ASSET_SCOPE, "rules", {"vehicle": self.asset_id})

    def test_assets_report_and_due_report_filter_by_visible_place(self):
        assets.move_equipment_asset(
            asset_id=self.asset_id,
            revision=1,
            place_kind="NAMED",
            place_name="Training room",
            **self.context(self.admin),
        )
        asset_report = reports.run_report(self.admin, ASSET_SCOPE, "assets")
        due_report = reports.run_report(self.admin, ASSET_SCOPE, "due", {"place": "Training room"})

        self.assertEqual(
            [column[0] for column in asset_report.columns],
            ["asset_id", "name", "category", "serial_number", "make", "model", "place", "status"],
        )
        self.assertEqual(asset_report.rows[0]["asset_id"], "SYN-REPORT-1")
        self.assertEqual(asset_report.rows[0]["place"], "Training room")
        self.assertEqual(asset_report.rows[0]["status"], "In service")
        self.assertEqual(due_report.total, 1)
        self.assertEqual(due_report.rows[0]["place"], "Training room")
        self.assertEqual(
            reports.run_report(self.admin, ASSET_SCOPE, "due", {"place": "Other room"}).total,
            0,
        )
        self.assertNotIn(reports.ASSET_REPORT, reports.available_reports(self.admin, VEHICLE_SCOPE))
        with self.assertRaises(reports.ReportAccessDenied):
            reports.run_report(self.admin, VEHICLE_SCOPE, reports.ASSET_REPORT)

    def test_retired_assets_are_not_reported_as_due(self):
        assets.retire_equipment_asset(
            asset_id=self.asset_id,
            revision=1,
            reason="Synthetic retired asset",
            **self.context(self.admin),
        )
        self.assertEqual(due_items(self.org, scope=ASSET_SCOPE), [])
        self.assertEqual(reports.run_report(self.admin, ASSET_SCOPE, "due").total, 0)
        self.assertEqual(
            reports.run_report(self.admin, ASSET_SCOPE, "due", {"asset": self.asset_id}).total,
            0,
        )

    def test_equipment_home_panel_uses_asset_rows_and_rule_links(self):
        modules = {INVENTORY, EQUIPMENT_MAINTENANCE}
        hook = registered_hooks("HOME_PANELS")["equipment_maintenance_attention"]
        with (
            test_agency_modules(modules),
            test_agency_modules(modules, agency_id=str(self.org.pk)),
        ):
            panel = hook(self.admin, datetime(2026, 12, 15, 12, tzinfo=UTC))
        self.assertEqual(panel["key"], EQUIPMENT_MAINTENANCE)
        self.assertEqual(panel["title"], "Equipment maintenance")
        self.assertEqual(panel["rows"][0]["subject"], "SYN-REPORT-1 — Synthetic monitor")
        self.assertIn(str(self.rule_id), panel["rows"][0]["url"])

    def test_equipment_reports_work_without_vehicle_subscription(self):
        modules = {INVENTORY, EQUIPMENT_MAINTENANCE}
        with (
            test_agency_modules(modules),
            test_agency_modules(modules, agency_id=str(self.org.pk)),
        ):
            result = reports.run_report(self.admin, ASSET_SCOPE, "due")
        self.assertEqual(result.total, 1)
        self.assertEqual(result.rows[0]["asset"], "SYN-REPORT-1 — Synthetic monitor")

    def test_equipment_alert_job_is_skipped_when_its_module_is_off(self):
        modules = {INVENTORY, VEHICLE_MAINTENANCE}
        with (
            test_agency_modules(modules),
            test_agency_modules(modules, agency_id=str(self.org.pk)),
        ):
            report = alerts.notify_due_alerts(
                str(self.org.pk),
                ASSET_SCOPE,
                now=datetime(2026, 12, 15, 12, tzinfo=UTC),
            )
        self.assertEqual((report.transitions, report.notifications, report.errors), (0, 0, 0))
        self.assertFalse(MaintenanceAlertEvent.objects.exists())

    def test_equipment_work_report_uses_asset_identity(self):
        work.post_work(
            scope=ASSET_SCOPE,
            asset_id=self.asset_id,
            text=WorkText(
                kind="REPAIR",
                performed_at=datetime(2026, 3, 1, 12, tzinfo=UTC),
                description="Synthetic battery replacement",
                performed_by="Station 1",
                rule_ids=(self.rule_id,),
            ),
            **self.context(self.admin),
        )
        result = reports.run_report(self.admin, ASSET_SCOPE, "work", {"asset": self.asset_id})
        self.assertEqual(result.total, 1)
        self.assertEqual(result.columns[0], ("asset", "Asset"))
        self.assertEqual(result.rows[0]["asset"], "SYN-REPORT-1 — Synthetic monitor")
        self.assertIn("Asset", reports.render_csv(result).decode("utf-8").splitlines()[0])

    def test_equipment_cost_report_groups_by_asset_and_exports_its_label(self):
        work.post_work(
            scope=ASSET_SCOPE,
            asset_id=self.asset_id,
            costs=WorkCosts(tax=Decimal("7.25")),
            text=WorkText(
                kind="REPAIR",
                performed_at=datetime(2026, 3, 1, 12, tzinfo=UTC),
                description="Synthetic equipment repair",
                performed_by="Station 1",
            ),
            **self.context(self.admin),
        )
        result = reports.run_report(
            self.admin, ASSET_SCOPE, "costs", {"asset": self.asset_id}
        )
        self.assertEqual(result.columns[0], ("asset", "Asset"))
        self.assertEqual(result.total, 1)
        self.assertEqual(result.rows[0]["total"], Decimal("7.25"))
        subject_total = next(row for row in result.summaries if row["group"] == "subject")
        self.assertEqual(subject_total["name"], "SYN-REPORT-1 — Synthetic monitor")
        self.assertIn("Asset", reports.render_csv(result).decode("utf-8").splitlines()[0])
