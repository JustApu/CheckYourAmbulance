"""Property reports and the two-way search (SPEC 10.13 PROP-14, 10.12 IRP-3, CST-3, CST-5, IAZ-2,
IAZ-5; issue #619)."""

import datetime
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError
from django.test import RequestFactory

from cya.authorization.inventory_bootstrap import bootstrap_inventory_access
from cya.inventory import assignment as assignments
from cya.inventory import property as assets
from cya.inventory import property_reports, reports, stock
from cya.inventory.models import Recipient
from cya.inventory.property_search_views import property_search
from cya.inventory.report_views import report_export, report_page
from cya.inventory.tests.test_property_assignment import AssignmentCase
from cya.inventory.tests.test_property_audits import AuditCase
from cya.inventory.tests.test_property_entitlements import EntitlementMixin
from cya.inventory.tests.test_property_quantities import QuantityCase
from cya.inventory.tests.test_property_recovery import RecoveryMixin
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
from cya.testing.agency_case import other_agency
from cya.testing.installed import requires_module

KINDS = (
    "property",
    "property_assignments",
    "property_accountable",
    "property_overdue",
    "property_permanent",
    "property_recovery",
    "property_incidents",
    "property_audits",
    "property_entitlements",
)


class ReportMixin:
    def read(self, kind, user=None, days=0, **filters):
        """The rows ``user`` reads ``days`` from now."""
        today = stock.agency_today(self.org) + datetime.timedelta(days=days)
        with (
            test_agency_modules({INVENTORY}),
            mock.patch.object(reports.stock, "agency_today", return_value=today),
        ):
            return list(reports.run_report(user or self.admin, kind, {"filters": filters}).rows)

    def one(self, kind, **kwargs):
        (row,) = self.read(kind, **kwargs)
        return row

    def page(self, view, user=None, path="/inventory/property/search/", method="get", **data):
        request = getattr(RequestFactory(), method)(path, data)
        request.cya_user = user or self.admin
        with test_agency_modules({INVENTORY}):
            return view(request)

    def search(self, text, user=None, status=200):
        response = self.page(property_search, user, q=text)
        self.assertEqual(response.status_code, status)
        return response.content.decode()

    def due(self, days):
        return (stock.agency_today(self.org) + datetime.timedelta(days=days)).isoformat()


class AssetReportTests(ReportMixin, AssignmentCase):
    def test_what_is_accountable_is_kept_apart_from_what_was_issued_for_good(self):
        other = self.add(values={"asset_tag": "B-1", "serial_number": "", "barcode": ""})
        third = self.add(values={"asset_tag": "C-1", "serial_number": "", "barcode": ""})
        self.assign(kind="INDEFINITE")
        self.assign(other, kind="PERMANENT", override_reason="Synthetic gift")
        self.act(assignments.return_assignment, self.assign(third, kind="INDEFINITE"))

        def tags(kind, **filters):
            return sorted(row["asset_tag"] for row in self.read(kind, **filters))

        self.assertEqual(tags("property_accountable"), ["A-100"])
        self.assertEqual(tags("property_permanent"), ["B-1"])
        self.assertEqual(tags("property_assignments"), ["A-100", "B-1", "C-1"])
        self.assertEqual(tags("property_assignments", accountability="RETURNED"), ["C-1"])
        self.assertEqual(tags("property", accountability="PERMANENTLY_ISSUED"), ["B-1"])
        # Issued for good is never overdue.
        self.assertEqual(tags("property_overdue", days=4000), [])

    def test_an_asset_row_shows_custody_location_and_responsibility(self):
        self.change(assets.move_asset, self.asset_id, location_id=self.other_station)
        self.change(assets.set_responsible, self.asset_id, recipient_id=self.unit)
        self.assign(kind="TEMPORARY", expected_return_on=self.due(5))
        for kind in ("property", "property_accountable"):
            row = self.one(kind)
            self.assertEqual(row["location"], "Synthetic station 2", kind)
            self.assertEqual(row["home_location"], "Synthetic station 1", kind)
            self.assertEqual(row["custodian"], "Synthetic Medic", kind)
            self.assertEqual(row["responsible"], "Synthetic Unit", kind)
            self.assertEqual(row["assignee"], "Synthetic Medic", kind)
            self.assertEqual(row["item_name"], "Synthetic cardiac monitor", kind)

    def test_a_return_is_overdue_the_day_after_it_was_expected(self):
        self.assign(kind="TEMPORARY", expected_return_on=self.due(5))
        self.assertEqual(self.read("property_overdue", days=5), [])
        self.assertEqual(self.one("property_overdue", days=6)["days_overdue"], 1)
        self.assertEqual(self.one("property_assignments", days=6)["overdue"], "OVERDUE")

    def test_an_assignment_keeps_its_own_date_and_its_item(self):
        assignment_id = self.assign(kind="INDEFINITE")
        first = assignments.PropertyAssignmentEvent.objects.get(assignment_id=assignment_id)
        self.act(assignments.return_assignment, assignment_id)
        row = self.one("property_assignments", item="monitor")
        self.assertEqual(row["assigned_at"], first.recorded_at)
        self.assertGreater(row["returned_at"], first.recorded_at)
        self.assertEqual(self.read("property_assignments", item="no such item"), [])

    def test_rows_follow_property_at_the_assets_current_home(self):
        self.assign(kind="INDEFINITE")
        self.allow("property", self.station)
        self.assertEqual(len(self.read("property_accountable", user=self.supervisor)), 1)
        self.change(assets.rehome_asset, self.asset_id, home_location_id=self.other_station)
        for kind in ("property", "property_assignments", "property_accountable"):
            self.assertEqual(self.read(kind, user=self.supervisor), [], kind)
        self.assertNotIn("A-100", self.search("Medic", self.supervisor))
        self.assertEqual(self.one("property_accountable")["home_location"], "Synthetic station 2")

    def test_another_asset_is_named_only_where_the_reader_may_see_it(self):
        target = self.add(
            home=self.other_station,
            values={"asset_tag": "HIDDEN-9", "serial_number": "", "barcode": ""},
        )
        self.assign(assignee_kind="ASSET", assignee_id=target, kind="INDEFINITE")
        self.allow("property", self.station)
        for kind in ("property", "property_assignments", "property_accountable"):
            self.assertEqual(self.one(kind, user=self.supervisor)["assignee"], "Another asset")
            self.assertEqual(self.read(kind, user=self.supervisor, holder="HIDDEN"), [])
        self.assertNotIn("A-100", self.search("HIDDEN-9", self.supervisor))
        self.assertNotIn("HIDDEN-9", self.search("A-100", self.supervisor))
        self.assertIn("HIDDEN-9", self.search("A-100"))

    def test_an_unknown_cost_is_counted_not_hidden(self):
        self.assign(kind="INDEFINITE")
        row = self.one("property_accountable")
        self.assertEqual((row["outstanding_value"], row["outstanding_unknown"]), ("", 1))
        self.allow("property")
        self.allow("financial_view", self.other_station)
        row = self.one("property_accountable", user=self.supervisor)
        self.assertEqual((row["outstanding_value"], row["outstanding_unknown"]), ("", ""))

    def test_values_need_financial_view_where_the_asset_belongs(self):
        self.change(
            assets.correct_cost, self.asset_id, acquisition_cost="1200.50", reason="Synthetic"
        )
        self.assign(kind="INDEFINITE")
        self.assertEqual(self.one("property_accountable")["outstanding_value"], Decimal("1200.50"))
        self.allow("property")
        self.allow("financial_view", self.other_station)
        for kind in ("property_accountable", "property_assignments"):
            row = self.one(kind, user=self.supervisor)
            self.assertEqual((kind, row["outstanding_value"]), (kind, ""))
        self.assertEqual(self.one("property", user=self.supervisor)["acquisition_cost"], "")

    def test_inactive_and_outside_recipients_keep_their_history(self):
        other = self.add(values={"asset_tag": "B-1", "serial_number": "", "barcode": ""})
        self.assign(kind="PERMANENT", override_reason="Synthetic gift")
        self.assign(other, assignee_id=self.unit, kind="INDEFINITE")
        Recipient.objects.filter(pk=self.person).update(active=False)
        row = self.one("property_permanent")
        self.assertEqual((row["assignee"], row["holder_state"]), ("Synthetic Medic", "INACTIVE"))
        row = self.one("property_accountable", holder="Unit")
        self.assertEqual((row["holder_state"], row["holder_outside"]), ("ACTIVE", "OUTSIDE"))
        self.assertIn("(inactive)", self.search("Medic"))
        self.assertIn("(outside the agency)", self.search("Unit"))

    def test_the_search_runs_both_ways(self):
        self.assign(kind="INDEFINITE")
        for text in ("A-100", "monitor", "SN-100", "MON-1"):
            page = self.search(text)
            self.assertIn("To be returned", page, text)
            self.assertIn("Synthetic Medic", page, text)
        page = self.search("medic")
        self.assertIn("To be returned", page)
        self.assertIn("A-100", page)
        assignment = assignments.open_assignment(self.org.pk, self.asset_id)
        self.act(assignments.return_assignment, str(assignment.pk))
        page = self.search("medic")
        self.assertNotIn("To be returned", page)
        self.assertIn("No longer out", page)
        self.assertIn("A-100", page)

    def test_the_search_finds_vehicles_and_places(self):
        with test_agency_modules({INVENTORY}, agency_id=self.org.pk):
            self.assign(
                assignee_kind="VEHICLE", vehicle_text="Synthetic Medic 7", kind="INDEFINITE"
            )
        self.assertIn("A-100", self.search("medic 7"))
        other = self.add(values={"asset_tag": "B-1", "serial_number": "", "barcode": ""})
        self.assign(
            other, assignee_kind="LOCATION", assignee_id=self.other_station, kind="INDEFINITE"
        )
        self.assertIn("B-1", self.search("station 2"))

    @requires_module("vehicle_checks")
    def test_a_fleet_vehicle_is_named_and_found_by_its_name(self):
        both = {INVENTORY, VEHICLE_CHECKS}
        with test_agency_modules(both, agency_id=self.org.pk):
            self.assign(
                assignee_kind="VEHICLE", assignee_id=str(self.vehicles[1].pk), kind="INDEFINITE"
            )
        self.assertEqual(self.one("property_accountable")["assignee"], "Synthetic B")
        self.assertIn("A-100", self.search("synthetic b"))
        self.assertNotIn("To be returned", self.search("synthetic a"))

    def test_a_search_confirms_no_one_the_viewer_may_not_see(self):
        self.assign(kind="INDEFINITE")
        self.allow("property", self.other_station)
        for text in ("Medic", "Nobody"):
            page = self.search(text, self.supervisor)
            self.assertIn(f"No property you may see matches “{text}”", page)
            self.assertNotIn("Synthetic Medic", page)

    def test_a_search_with_no_text_or_odd_text_is_safe(self):
        self.assertNotIn("No property you may see", self.search("   "))
        for text in ("%", "_", "'; --", "é" * 300, "\x00"):
            self.assertIn("No property you may see matches", self.search(text), repr(text))

    def test_the_search_needs_property_and_fails_closed(self):
        self.assertEqual(self.page(property_search, self.crew, q="A-100").status_code, 403)
        self.assertEqual(self.page(property_search, method="post", q="A").status_code, 405)
        with (
            mock.patch.object(property_reports, "search", side_effect=DatabaseError),
            self.assertLogs("cya.inventory.property_search_views", "ERROR"),
        ):
            self.assertEqual(self.page(property_search, q="A-100").status_code, 503)
        with mock.patch.object(reports, "MAX_SOURCE_ROWS", 0):
            self.assertIn("more specific", self.search("A-100", status=400))

    def test_the_reports_need_property(self):
        for kind in KINDS:
            with self.subTest(kind), self.assertRaises(reports.ReportAccessDenied):
                self.read(kind, user=self.crew)
        self.allow("property", self.station)
        with test_agency_modules({INVENTORY}):
            available = reports.available_reports(self.supervisor)
        self.assertEqual([kind for kind in available if kind.startswith("property")], list(KINDS))

    def test_a_property_report_is_shown_and_exported(self):
        self.assign(kind="INDEFINITE")
        for kind in KINDS:
            page = self.page(report_page, path="/inventory/reports/", report=kind, run="1")
            self.assertEqual(page.status_code, 200, kind)
        response = self.page(
            report_export,
            path="/inventory/reports/export/",
            report="property_accountable",
            format="csv",
            filter_holder="medic",
            operation_id=str(uuid4()),
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"A-100", response.content)

    def test_another_agency_sees_nothing_of_it(self):
        self.assign(kind="INDEFINITE")
        _org, outsider = other_agency()
        bootstrap_inventory_access(str(_org.pk))
        for kind in KINDS:
            self.assertEqual(self.read(kind, user=outsider), [], kind)
        self.assertIn("No property you may see matches", self.search("A-100", outsider))


class QuantityReportTests(ReportMixin, QuantityCase):
    def test_what_is_left_of_a_part_returned_quantity_is_still_overdue(self):
        body = self.assign_quantity(5, kind="TEMPORARY", expected_return_on=self.due(3))
        self.invoke(
            assignments.return_assignment,
            assignment_id=body["assignment_id"],
            revision=1,
            quantity=2,
            location_id=self.shelf,
        )
        row = self.one("property_overdue", days=4)
        self.assertEqual((row["outstanding_quantity"], row["days_overdue"]), (3, 1))
        self.assertEqual(row["outstanding_value"], Decimal("6"))
        self.assertEqual(self.one("property_assignments")["accountability"], "ACCOUNTABLE")

    def test_a_part_issued_for_good_is_in_both_reports(self):
        body = self.assign_quantity(5)
        self.invoke(
            assignments.convert_assignment,
            assignment_id=body["assignment_id"],
            revision=1,
            kind="PERMANENT",
            quantity=2,
            reason="Synthetic",
        )
        self.assertEqual(self.one("property_accountable")["outstanding_quantity"], 3)
        row = self.one("property_permanent")
        self.assertEqual((row["issued_quantity"], row["issued_value"]), (2, Decimal("4")))
        self.assertIsNotNone(row["issued_at"])
        self.assertIn("Permanently issued", self.search("battery"))
        self.assertIn("To be returned", self.search("Medic"))


class RecoveryReportTests(ReportMixin, RecoveryMixin, AssignmentCase):
    def test_a_recovery_reports_each_line_and_how_it_ended(self):
        other = self.add(
            home=self.other_station,
            values={"asset_tag": "B-1", "serial_number": "", "barcode": ""},
        )
        first, second = self.assign(kind="INDEFINITE"), self.assign(other, kind="INDEFINITE")
        self.start()
        self.act(assignments.return_assignment, first)
        self.exception(second)
        rows = {row["asset_tag"]: row for row in self.read("property_recovery", status="OPEN")}
        self.assertEqual(
            (rows["A-100"]["recovered_quantity"], rows["A-100"]["outstanding_quantity"]), (1, 0)
        )
        self.assertEqual((rows["B-1"]["disposition"], rows["B-1"]["settled"]), ("LOST", "SETTLED"))
        self.finish()
        self.assertEqual(self.read("property_recovery", status="OPEN"), [])
        self.assertEqual(len(self.read("property_recovery", status="FINISHED")), 2)
        self.allow("property", self.station)
        self.assertEqual(self.one("property_recovery", user=self.supervisor)["asset_tag"], "A-100")


class AuditReportTests(ReportMixin, AuditCase):
    def test_incidents_report_what_happened_where_the_viewer_manages_property(self):
        incident = self.report(condition_id=self.damaged)
        row = self.one("property_incidents")
        self.assertEqual(
            (row["asset_tag"], row["kind"], row["status"], row["reported_condition"]),
            ("A-100", "DAMAGE", "OPEN", "Damaged"),
        )
        self.resolve(incident, "RECORDED", reason="Synthetic")
        self.assertEqual(self.one("property_incidents")["outcome"], "RECORDED")
        self.allow("property", self.other_station)
        self.assertEqual(self.read("property_incidents", user=self.supervisor), [])

    def test_a_written_off_asset_is_no_longer_accountable_and_stays_in_history(self):
        self.assign_to(self.person, kind="TEMPORARY", expected_return_on=self.due(1))
        self.assertEqual(len(self.read("property_overdue", days=9)), 1)
        self.resolve(self.report(), "WRITTEN_OFF", reason="Synthetic")
        self.assertEqual(self.read("property_accountable"), [])
        self.assertEqual(self.read("property_overdue", days=9), [])
        row = self.one("property_assignments")
        self.assertEqual((row["accountability"], row["outstanding_value"]), ("CLOSED", ""))
        self.assertIn("Not returned: asset closed", self.search("Medic"))

    def test_audit_findings_need_the_audits_place_and_the_propertys(self):
        audit_id = self.open()
        self.record(audit_id, {"asset_code": "A-100"})
        self.finish(audit_id)
        rows = {row["asset_tag"]: row["finding"] for row in self.read("property_audits")}
        self.assertEqual(rows, {"A-100": "FOUND_OK", "A-101": "MISSING"})
        # Property at the asset's home alone does not open an audit of the whole agency.
        self.allow("property", self.station)
        self.assertEqual(self.read("property_audits", user=self.supervisor), [])
        self.allow("property")
        self.assertEqual(len(self.read("property_audits", user=self.supervisor)), 2)


class EntitlementReportTests(ReportMixin, EntitlementMixin, AssignmentCase):
    def test_entitlements_report_what_active_people_are_missing(self):
        self.template(self.entry(quantity=2))
        self.assign(kind="INDEFINITE")
        row = self.one("property_entitlements", holder="medic")
        self.assertEqual(
            (row["held_quantity"], row["missing_quantity"], row["status"]), (1, 1, "MISSING")
        )
        # Another location's property is not counted for a reader who may not see it.
        self.allow("property", self.other_station)
        row = self.one("property_entitlements", user=self.supervisor, holder="medic")
        self.assertEqual(row["held_quantity"], 0)
        Recipient.objects.filter(pk=self.person).update(active=False)
        self.assertEqual(self.read("property_entitlements"), [])
