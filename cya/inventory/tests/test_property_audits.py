"""Accountable property audits and their reconciliation (SPEC 10.13 PROP-10, PROP-11, PROP-12,
10.5 IAZ-2, IAZ-5, DSC-1, AC-52 (6); issue #616)."""

import datetime
import importlib
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent
from cya.inventory import assignment as assignments
from cya.inventory import discrepancies
from cya.inventory import property as assets
from cya.inventory import property_audits as audits
from cya.inventory.discrepancy_views import discrepancy_detail
from cya.inventory.models import (
    CatalogItem,
    InventoryDiscrepancy,
    InventoryDiscrepancyEvent,
    LedgerTransaction,
    PropertyAssetEvent,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyAudit,
    PropertyAuditEvent,
    PropertyAuditExpected,
    PropertyAuditFinding,
    PropertyAuditResolution,
    PropertyAuditSchedule,
    PropertyAuditScheduleEvent,
)
from cya.inventory.property_audit_views import audit_detail, audit_list, schedule_list
from cya.inventory.tests.test_property_incidents import IncidentCase
from cya.inventory.tests.test_property_quantities import QuantityCase
from cya.routing.modules import INVENTORY, test_agency_modules

RULES = "cya.inventory.migrations.0066_property_audit_rules"
SECOND = {"asset_tag": "A-101", "serial_number": "SN-101", "barcode": "BC-101"}


class AuditCase(IncidentCase):
    def setUp(self):
        super().setUp()
        self.second_id = self.add(values=SECOND, home=self.other_station)

    def open(self, scope=None, actor=None, **kwargs):
        if "schedule_id" not in kwargs:
            kwargs["scope"] = scope or {}
        return self.invoke(audits.open_audit, actor, **kwargs).body["audit_id"]

    def open_refused(self, scope=None, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.open(scope, actor, **kwargs)
        return raised.exception.reason_code

    def expected_assets(self, audit_id):
        return sorted(
            str(pk)
            for pk in PropertyAuditExpected.objects.filter(audit_id=audit_id).values_list(
                "asset_id", flat=True
            )
            if pk
        )

    def record(self, audit_id, *findings, actor=None):
        return self.invoke(
            audits.record_findings, actor, audit_id=audit_id, findings=list(findings)
        )

    def record_refused(self, audit_id, *findings, actor=None):
        with self.assertRaises(CommandRefused) as raised:
            self.record(audit_id, *findings, actor=actor)
        return raised.exception.reason_code

    def revision(self, audit_id):
        return PropertyAudit.objects.get(pk=audit_id).revision

    def finish(self, audit_id, actor=None):
        return self.invoke(
            audits.finish_audit, actor, audit_id=audit_id, revision=self.revision(audit_id)
        )

    def reconcile(self, audit_id, finding_id, outcome, actor=None, **kwargs):
        return self.invoke(
            audits.reconcile_finding,
            actor,
            audit_id=audit_id,
            finding_id=finding_id,
            revision=self.revision(audit_id),
            outcome=outcome,
            **kwargs,
        )

    def reconcile_refused(self, audit_id, finding_id, outcome, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.reconcile(audit_id, finding_id, outcome, actor, **kwargs)
        return raised.exception.reason_code

    def current(self, audit_id):
        return {
            str(row.asset_id or row.assignment_id): row
            for row in PropertyAuditFinding.objects.filter(
                audit_id=audit_id, replaced_by__isnull=True
            )
        }

    def deny(self, permission, location_id):
        from cya.inventory.grants import set_inventory_grant

        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission=permission,
                location_id=location_id,
                effect="DENY",
                **self.context(self.admin),
            )


class ScopeTests(AuditCase):
    def test_the_whole_agency_expects_every_outstanding_asset_and_excludes_closed_ones(self):
        retired = self.add(values={"asset_tag": "A-102", "serial_number": "SN-102"})
        incident_id = self.report(asset_id=retired)
        self.resolve(incident_id, "WRITTEN_OFF", reason="Synthetic beyond repair")
        issued = self.add(values={"asset_tag": "A-103", "serial_number": "SN-103"})
        self.assign_to(self.person, issued, kind="PERMANENT")
        audit_id = self.open()
        self.assertEqual(self.expected_assets(audit_id), sorted([self.asset_id, self.second_id]))
        row = PropertyAudit.objects.get(pk=audit_id)
        self.assertEqual((row.status, row.revision, row.home_location_id), ("OPEN", 1, None))
        self.assertEqual(
            list(PropertyAuditEvent.objects.filter(audit=row).values_list("event_type", flat=True)),
            ["OPENED"],
        )
        self.assertTrue(
            AuditEvent.objects.filter(target_type="PROPERTY_AUDIT", target_id=audit_id).exists()
        )

    def test_each_narrowing_selects_only_its_property(self):
        category = CatalogItem.objects.get(pk=self.item_id).category
        self.change(assets.set_responsible, self.asset_id, recipient_id=self.unit)
        self.change(assets.move_asset, self.second_id, location_id=self.station)
        third = self.add(values={"asset_tag": "A-104", "serial_number": "SN-104"})
        self.assign_to(self.person, third)
        fourth = self.add(values={"asset_tag": "A-105", "serial_number": "SN-105"})
        # A free-text ambulance needs an agency without vehicle checks (MOV-4).
        with test_agency_modules({INVENTORY}, agency_id=self.org.pk):
            self.change(
                assignments.assign,
                fourth,
                assignee_kind="VEHICLE",
                vehicle_text="Synthetic Medic 7",
                kind="INDEFINITE",
            )
        cases = (
            ({"home_location_id": self.other_station}, [self.second_id]),
            ({"category": category}, sorted([self.asset_id, self.second_id, third, fourth])),
            ({"category": "Synthetic none"}, []),
            ({"location_id": self.station}, [self.second_id]),
            ({"custodian_id": self.person}, [third]),
            ({"responsible_id": self.unit}, [self.asset_id]),
            ({"vehicle_text": "Synthetic Medic 7"}, [fourth]),
        )
        for scope, expected in cases:
            with self.subTest(scope=scope):
                self.assertEqual(self.expected_assets(self.open(scope)), expected)

    def test_a_scope_narrows_by_at_most_one_and_names_known_records(self):
        for scope in (
            {"category": "x", "custodian_id": self.person},
            {"location_id": str(uuid4())},
            {"unknown": "x"},
            {"vehicle_text": "a\nb"},
        ):
            with self.subTest(scope=scope):
                self.assertEqual(self.open_refused(scope), "INVALID_SCOPE")
        self.assertFalse(PropertyAudit.objects.exists())

    def test_opening_needs_property_at_the_scope_home(self):
        self.allow("property", self.other_station)
        with self.assertRaises(CommandDenied):
            self.open({}, self.supervisor)
        with self.assertRaises(CommandDenied):
            self.open({"home_location_id": self.station}, self.supervisor)
        audit_id = self.open({"home_location_id": self.other_station}, self.supervisor)
        self.assertEqual(self.expected_assets(audit_id), [self.second_id])

    def test_a_scope_over_the_limit_is_refused(self):
        with mock.patch.object(audits, "MAX_AUDIT_EXPECTED", 1):
            self.assertEqual(self.open_refused(), "AUDIT_SCOPE_TOO_LARGE")

    def test_an_over_large_scope_stops_reading_at_the_limit(self):
        # Two assets are in scope: the asset read stops one past a limit of one, and neither the
        # quantity assignments nor any assignment's latest event is read.
        with (
            mock.patch.object(audits, "MAX_AUDIT_EXPECTED", 1),
            mock.patch.object(audits, "_quantity_candidates", side_effect=AssertionError),
            mock.patch.object(audits, "latest_event", side_effect=AssertionError),
            CaptureQueriesContext(connection) as queries,
        ):
            self.assertEqual(self.open_refused(), "AUDIT_SCOPE_TOO_LARGE")
        self.assertTrue(
            any(
                "FROM `property_asset`" in query["sql"] and "LIMIT 2" in query["sql"]
                for query in queries.captured_queries
            )
        )
        self.assertFalse(PropertyAudit.objects.exists())

    def test_text_scopes_match_exactly_before_the_limit(self):
        # The database compares case-insensitively, the scope exactly: a category that differs only
        # in case must neither fill the candidate limit nor be expected.
        # The fixture item has no category; give it one with letters so the scope filters.
        from cya.inventory import catalog
        from cya.inventory.tests.test_property import MONITOR

        item = CatalogItem.objects.get(pk=self.item_id)
        category = "Synthetic Monitors"
        self.invoke(
            catalog.update_item,
            item_id=self.item_id,
            revision=item.revision,
            values={**MONITOR, "category": category},
        )
        self.assertNotEqual(category.swapcase(), category)
        with (
            mock.patch.object(audits, "MAX_AUDIT_EXPECTED", 1),
            CaptureQueriesContext(connection) as queries,
        ):
            audit_id = self.open({"category": category.swapcase()})
        self.assertEqual(self.expected_assets(audit_id), [])
        candidate_reads = [
            query["sql"]
            for query in queries.captured_queries
            if "FROM `property_asset`" in query["sql"] and "LIMIT" in query["sql"]
        ]
        self.assertTrue(candidate_reads)
        self.assertTrue(all("utf8mb4_bin" in sql for sql in candidate_reads))


class FindingTests(AuditCase):
    def test_two_auditors_record_together_and_each_is_attributed(self):
        # A whole-agency audit is run with property at the root; the first station is denied.
        self.allow("property")
        self.deny("property", self.station)
        audit_id = self.open()
        self.record(audit_id, {"asset_code": "A-100"})
        self.record(audit_id, {"asset_code": "BC-101"}, actor=self.supervisor)
        rows = self.current(audit_id)
        self.assertEqual(rows[self.asset_id].actor_user_id, self.admin.pk)
        self.assertEqual(rows[self.second_id].actor_user_id, self.supervisor.pk)
        self.assertEqual({row.kind for row in rows.values()}, {"FOUND_OK"})
        # The supervisor may not record an asset at a home location they may not see.
        audit_two = self.open()
        self.assertEqual(
            self.record_refused(audit_two, {"asset_code": "SN-100"}, actor=self.supervisor),
            "ASSET_NOT_VISIBLE",
        )

    def test_kinds_are_derived_and_a_finding_is_replaced_never_edited(self):
        audit_id = self.open({"home_location_id": self.station})
        self.record(audit_id, {"asset_code": "A-100", "found_location_id": self.other_station})
        first = self.current(audit_id)[self.asset_id]
        self.assertEqual(first.kind, "WRONG_ASSIGNMENT")
        self.assertEqual(
            self.record_refused(audit_id, {"asset_code": "A-100"}), "DUPLICATE_FINDING"
        )
        self.record(
            audit_id, {"asset_code": "A-100", "damaged": True, "replaces_finding_id": str(first.pk)}
        )
        second = self.current(audit_id)[self.asset_id]
        self.assertEqual((second.kind, second.replaces_id), ("DAMAGED", first.pk))
        self.assertEqual(
            self.record_refused(
                audit_id, {"asset_code": "A-100", "replaces_finding_id": str(first.pk)}
            ),
            "FINDING_ALREADY_REPLACED",
        )
        # Property outside the scope is unexpected.
        self.record(audit_id, {"asset_code": "A-101"})
        self.assertEqual(self.current(audit_id)[self.second_id].kind, "UNEXPECTED")
        self.assertEqual(self.record_refused(audit_id, {"asset_code": "NOPE"}), "ASSET_NOT_FOUND")
        self.assertEqual(
            self.record_refused(audit_id, {"asset_code": "A-100"}, {"asset_code": "A-100"}),
            "DUPLICATE_FINDING",
        )

    def test_a_condition_is_the_assets_own_event(self):
        audit_id = self.open()
        self.record(audit_id, {"asset_code": "A-100", "condition_id": self.fair})
        finding = self.current(audit_id)[self.asset_id]
        event = PropertyAssetEvent.objects.get(pk=finding.condition_event_id)
        self.assertEqual(
            (event.event_type, event.command_id, str(event.condition_id)),
            ("CONDITION_CHANGED", finding.command_id, self.fair),
        )
        self.assertEqual(str(self.row(self.asset_id).condition_id), self.fair)
        # The same condition again records no second event.
        self.record(
            audit_id,
            {
                "asset_code": "A-100",
                "condition_id": self.fair,
                "replaces_finding_id": str(finding.pk),
            },
        )
        self.assertIsNone(self.current(audit_id)[self.asset_id].condition_event_id)

    def test_findings_are_recorded_only_on_an_open_audit(self):
        audit_id = self.open()
        self.invoke(audits.cancel_audit, audit_id=audit_id, revision=1, reason="Synthetic stop")
        self.assertEqual(self.record_refused(audit_id, {"asset_code": "A-100"}), "AUDIT_NOT_OPEN")
        row = PropertyAudit.objects.get(pk=audit_id)
        self.assertEqual(
            (row.status, row.revision, row.cancel_reason), ("CANCELLED", 2, "Synthetic stop")
        )
        self.assertFalse(InventoryDiscrepancy.objects.exists())


class FinishTests(AuditCase):
    def test_finishing_marks_missing_and_opens_one_discrepancy_per_finding(self):
        third = self.add(values={"asset_tag": "A-104", "serial_number": "SN-104"})
        audit_id = self.open({"home_location_id": self.station})
        self.record(audit_id, {"asset_code": "A-100"}, {"asset_code": "A-101"})
        before = (
            {pk: self.row(pk).revision for pk in (self.asset_id, self.second_id, third)},
            PropertyAssignment.objects.count(),
            LedgerTransaction.objects.count(),
        )
        self.finish(audit_id)
        rows = self.current(audit_id)
        self.assertEqual(rows[third].kind, "MISSING")
        self.assertEqual(rows[self.second_id].kind, "UNEXPECTED")
        self.assertEqual(rows[self.asset_id].kind, "FOUND_OK")
        opened = InventoryDiscrepancy.objects.filter(kind="PROPERTY_FINDING")
        self.assertEqual(
            sorted(str(row.source_audit_finding_id) for row in opened),
            sorted([str(rows[third].pk), str(rows[self.second_id].pk)]),
        )
        self.assertEqual(
            {str(row.location_id) for row in opened}, {self.station, self.other_station}
        )
        audit = PropertyAudit.objects.get(pk=audit_id)
        self.assertEqual((audit.status, audit.revision), ("FINISHED", 2))
        # AC-52 (6): nothing is reassigned, moved, returned or written off.
        self.assertEqual(
            before,
            (
                {pk: self.row(pk).revision for pk in (self.asset_id, self.second_id, third)},
                PropertyAssignment.objects.count(),
                LedgerTransaction.objects.count(),
            ),
        )
        with self.assertRaises(CommandRefused) as raised:
            self.finish(audit_id)
        self.assertEqual(raised.exception.reason_code, "AUDIT_NOT_OPEN")

    def test_an_audit_with_nothing_to_reconcile_finishes_reconciled(self):
        audit_id = self.open({"home_location_id": self.station})
        self.record(audit_id, {"asset_code": "A-100"})
        self.finish(audit_id)
        self.assertEqual(PropertyAudit.objects.get(pk=audit_id).status, "RECONCILED")
        self.assertFalse(InventoryDiscrepancy.objects.exists())

    def test_finishing_at_a_stale_revision_is_refused(self):
        audit_id = self.open()
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(audits.finish_audit, audit_id=audit_id, revision=2)
        self.assertEqual(raised.exception.reason_code, "STALE_REVISION")


class ReconcileTests(AuditCase):
    def finished(self):
        audit_id = self.open({"home_location_id": self.station})
        self.record(audit_id, {"asset_code": "A-100", "damaged": True})
        self.finish(audit_id)
        return audit_id, str(self.current(audit_id)[self.asset_id].pk)

    def test_outcomes_are_recorded_and_the_audit_ends_reconciled(self):
        audit_id, finding_id = self.finished()
        self.assertEqual(
            self.reconcile_refused(audit_id, finding_id, "NO_ACTION"), "REASON_REQUIRED"
        )
        self.assertEqual(
            self.reconcile_refused(audit_id, finding_id, "RECORDS_CORRECTED"), "LINK_REQUIRED"
        )
        other = PropertyAssetEvent.objects.filter(asset_id=self.second_id).first()
        self.assertEqual(
            self.reconcile_refused(
                audit_id,
                finding_id,
                "RECORDS_CORRECTED",
                link_kind="asset_event",
                link_id=str(other.pk),
            ),
            "LINK_NOT_OF_ASSET",
        )
        own = PropertyAssetEvent.objects.filter(asset_id=self.asset_id).first()
        self.reconcile(
            audit_id, finding_id, "RECORDS_CORRECTED", link_kind="asset_event", link_id=str(own.pk)
        )
        resolution = PropertyAuditResolution.objects.get(finding_id=finding_id)
        self.assertEqual(resolution.asset_event_id, own.pk)
        audit = PropertyAudit.objects.get(pk=audit_id)
        self.assertEqual((audit.status, audit.revision), ("RECONCILED", 3))
        self.assertEqual(
            self.reconcile_refused(audit_id, finding_id, "CONFIRMED_RECORD"),
            "AUDIT_NOT_FINISHED",
        )

    def test_an_incident_of_the_asset_may_be_linked(self):
        audit_id, finding_id = self.finished()
        incident_id = self.report()
        self.reconcile(
            audit_id, finding_id, "RECORDS_CORRECTED", link_kind="incident", link_id=incident_id
        )
        self.assertEqual(
            str(PropertyAuditResolution.objects.get(finding_id=finding_id).incident_id),
            incident_id,
        )

    def test_reconciling_needs_property_at_the_scope_and_adjust_at_the_home(self):
        audit_id, finding_id = self.finished()
        self.allow("property")
        with self.assertRaises(CommandDenied):
            self.reconcile(audit_id, finding_id, "CONFIRMED_RECORD", self.supervisor)
        self.allow("adjust", self.station)
        self.reconcile(audit_id, finding_id, "CONFIRMED_RECORD", self.supervisor)
        self.assertEqual(PropertyAudit.objects.get(pk=audit_id).status, "RECONCILED")

    def test_an_audit_is_kept_apart_from_possession_verification(self):
        audit_id, finding_id = self.finished()
        self.reconcile(audit_id, finding_id, "NO_ACTION", reason="Synthetic cosmetic")
        # Nothing here writes an assignment event (a possession confirmation is one, PROP-8).
        self.assertFalse(PropertyAssignmentEvent.objects.exists())


class ScheduleTests(AuditCase):
    def set(self, scope=None, actor=None, **kwargs):
        kwargs.setdefault("interval_unit", "MONTHS")
        kwargs.setdefault("interval_count", 1)
        kwargs.setdefault("anchor_on", "2026-01-31")
        return self.invoke(audits.set_schedule, actor, scope=scope or {}, **kwargs).body[
            "schedule_id"
        ]

    def set_refused(self, scope=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.set(scope, **kwargs)
        return raised.exception.reason_code

    def test_a_schedule_is_set_due_opened_and_stopped(self):
        schedule_id = self.set({"home_location_id": self.station})
        schedule = PropertyAuditSchedule.objects.get(pk=schedule_id)
        self.assertEqual(audits.next_due(schedule), datetime.date(2026, 1, 31))
        self.assertEqual(audits.due_state(schedule, datetime.date(2026, 2, 1)), "overdue")
        self.assertEqual(audits.due_state(schedule, datetime.date(2026, 1, 31)), "due")
        audit_id = self.open(schedule_id=schedule_id)
        audit = PropertyAudit.objects.get(pk=audit_id)
        self.assertEqual(
            (str(audit.home_location_id), audit.due_on), (self.station, datetime.date(2026, 1, 31))
        )
        # The month after the 31st ends on the last day of February.
        self.assertEqual(audits.next_due(schedule), datetime.date(2026, 2, 28))
        self.assertEqual(self.set_refused({"home_location_id": self.station}), "SCHEDULE_EXISTS")
        self.invoke(audits.stop_schedule, schedule_id=schedule_id, revision=1)
        schedule.refresh_from_db()
        self.assertEqual((schedule.active, schedule.revision), (False, 2))
        self.assertEqual(self.open_refused(schedule_id=schedule_id), "SCHEDULE_STOPPED")
        # Setting the scope again restarts the same schedule.
        self.assertEqual(
            self.set({"home_location_id": self.station}, interval_unit="WEEKS"), schedule_id
        )
        schedule.refresh_from_db()
        self.assertEqual(
            (schedule.active, schedule.interval_unit, schedule.revision), (True, "WEEKS", 3)
        )
        self.assertEqual(
            list(
                PropertyAuditScheduleEvent.objects.filter(schedule=schedule)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["SET", "STOPPED", "SET"],
        )

    def test_a_recurrence_is_checked(self):
        for kwargs in (
            {"interval_unit": "YEARS"},
            {"interval_count": 0},
            {"interval_count": 366},
            {"anchor_on": "2026-02-30"},
        ):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.set_refused(**kwargs), "INVALID_RECURRENCE")

    def test_the_database_keys_a_schedule_by_its_scope(self):
        first = self.set({"home_location_id": self.station})
        second = self.set({"home_location_id": self.other_station})
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT id, scope_key FROM property_audit_schedule WHERE id IN (%s, %s)",
                [first, second],
            )
            keys = dict(cursor.fetchall())
            self.assertEqual(len(set(keys.values())), 2)
            cursor.execute(
                "SELECT NON_UNIQUE, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) "
                "FROM information_schema.STATISTICS WHERE TABLE_SCHEMA = DATABASE() "
                "AND TABLE_NAME = 'property_audit_schedule' "
                "AND INDEX_NAME = 'prop_audit_sched_scope_key' GROUP BY NON_UNIQUE"
            )
            self.assertEqual(list(cursor.fetchall()), [(0, "organization_id,scope_key")])

    def test_two_first_sets_of_one_scope_have_one_winner(self):
        def set_one(actor):
            try:
                return self.set({"home_location_id": self.station}, actor)
            except CommandRefused as error:
                return error
            finally:
                connection.close()

        self.allow("property")
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(set_one, (self.admin, self.supervisor)))
        refused = [result for result in results if isinstance(result, CommandRefused)]
        self.assertEqual([error.reason_code for error in refused], ["SCHEDULE_EXISTS"])
        self.assertEqual(PropertyAuditSchedule.objects.count(), 1)


class AuditDatabaseTests(AuditCase):
    def test_records_and_history_are_fixed(self):
        audit_id = self.open()
        self.record(audit_id, {"asset_code": "A-100"})
        for sql in (
            "UPDATE property_audit SET title='Forged' WHERE id=%s",
            "UPDATE property_audit SET status='CANCELLED', revision=2 WHERE id=%s",
            "DELETE FROM property_audit WHERE id=%s",
            "UPDATE property_audit_expected SET entry_number=9 WHERE audit_id=%s",
            "DELETE FROM property_audit_expected WHERE audit_id=%s",
            "UPDATE property_audit_finding SET kind='MISSING' WHERE audit_id=%s",
            "DELETE FROM property_audit_finding WHERE audit_id=%s",
            "UPDATE property_audit_event SET sequence=5 WHERE audit_id=%s",
            "DELETE FROM property_audit_event WHERE audit_id=%s",
        ):
            with self.subTest(sql=sql), self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql, [audit_id])
        self.assertEqual(PropertyAudit.objects.get(pk=audit_id).status, "OPEN")

    def test_an_audit_is_opened_only_by_its_command(self):
        with self.assertRaisesRegex(DatabaseError, "opened only by its command"):
            with transaction.atomic():
                PropertyAudit.objects.create(
                    organization=self.org,
                    opened_by=self.admin,
                    opened_at=PropertyAssetEvent.objects.first().recorded_at,
                )

    def test_a_property_finding_discrepancy_is_opened_only_by_the_audit_finish(self):
        audit_id = self.open({"home_location_id": self.station})
        self.record(audit_id, {"asset_code": "A-100", "damaged": True})
        finding = self.current(audit_id)[self.asset_id]
        with self.assertRaisesRegex(DatabaseError, "opened by its audit finish"):
            with transaction.atomic():
                InventoryDiscrepancy.objects.create(
                    organization=self.org,
                    kind="PROPERTY_FINDING",
                    location_id=self.station,
                    summary="Forged",
                    source_audit_finding=finding,
                    opened_at=finding.recorded_at,
                )

    def test_no_correction_is_linked_to_a_property_finding_discrepancy(self):
        audit_id = self.open({"home_location_id": self.station})
        self.record(audit_id, {"asset_code": "A-100", "damaged": True})
        self.finish(audit_id)
        discrepancy = InventoryDiscrepancy.objects.get(kind="PROPERTY_FINDING")
        opened = InventoryDiscrepancyEvent.objects.get(discrepancy=discrepancy)
        # A raw insert, attributed like the opening, is refused before any other rule.
        with self.assertRaisesRegex(DatabaseError, "property finding discrepancy links no"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    "INSERT INTO inventory_discrepancy_event (id, organization_id, "
                    "discrepancy_id, command_id, actor_user_id, actor_roles_at_time, "
                    "actor_custom_roles_at_time, sequence, event_type, status, assignee_id, note, "
                    "correction_transaction_id, recorded_at) VALUES "
                    "(%s,%s,%s,%s,%s,'[]','[]',2,'CORRECTION_LINKED','OPEN',NULL,'',%s,%s)",
                    [
                        str(uuid4()),
                        str(self.org.pk),
                        str(discrepancy.pk),
                        str(opened.command_id),
                        str(opened.actor_user_id),
                        str(uuid4()),
                        opened.recorded_at,
                    ],
                )
        self.assertEqual(
            InventoryDiscrepancyEvent.objects.filter(discrepancy=discrepancy).count(), 1
        )

    def test_the_reverse_guard_refuses_while_audits_exist(self):
        from django.apps import apps as live_apps

        rules = importlib.import_module(RULES)
        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_audits(live_apps, editor)
        self.open()
        with self.assertRaisesRegex(RuntimeError, "property audits"):
            rules.refuse_reverse_with_audits(live_apps, editor)


class QuantityAuditTests(QuantityCase):
    def test_a_quantity_is_expected_by_its_outstanding_amount_and_counted(self):
        assignment_id = self.assign_quantity(5)["assignment_id"]
        audit_id = self.invoke(audits.open_audit, scope={}).body["audit_id"]
        entry = PropertyAuditExpected.objects.get(audit_id=audit_id)
        self.assertEqual((str(entry.assignment_id), entry.outstanding_quantity), (assignment_id, 5))
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(
                audits.record_findings,
                audit_id=audit_id,
                findings=[
                    {"assignment_id": assignment_id, "quantity": 3, "condition_id": str(uuid4())}
                ],
            )
        self.assertEqual(raised.exception.reason_code, "INVALID_CONDITION")
        self.invoke(
            audits.record_findings,
            audit_id=audit_id,
            findings=[{"assignment_id": assignment_id, "quantity": 3}],
        )
        finding = PropertyAuditFinding.objects.get(audit_id=audit_id)
        self.assertEqual((finding.kind, finding.counted_quantity), ("QUANTITY_SHORT", 3))
        before = (self.latest(assignment_id), LedgerTransaction.objects.count())
        self.invoke(audits.finish_audit, audit_id=audit_id, revision=1)
        discrepancy = InventoryDiscrepancy.objects.get(source_audit_finding=finding)
        self.assertEqual((discrepancy.kind, discrepancy.quantity), ("PROPERTY_FINDING", 2))
        self.assertEqual(before, (self.latest(assignment_id), LedgerTransaction.objects.count()))

    def open_queries(self):
        with CaptureQueriesContext(connection) as queries:
            audit_id = self.invoke(audits.open_audit, scope={}).body["audit_id"]
        return audit_id, len(queries.captured_queries)

    def test_opening_reads_quantities_in_a_fixed_number_of_queries(self):
        self.assign_quantity(1)
        with mock.patch.object(audits, "latest_event", side_effect=AssertionError):
            one, few = self.open_queries()
            self.assign_quantity(1)
            self.assign_quantity(1)
            three, more = self.open_queries()
        self.assertEqual(PropertyAuditExpected.objects.filter(audit_id=one).count(), 1)
        self.assertEqual(PropertyAuditExpected.objects.filter(audit_id=three).count(), 3)
        self.assertEqual(few, more)

    def test_a_quantity_not_expected_is_recorded_as_unexpected(self):
        assignment_id = self.assign_quantity(4)["assignment_id"]
        permanent = self.assign_quantity(1, kind="PERMANENT")["assignment_id"]
        audit_id = self.invoke(audits.open_audit, scope={"category": "Synthetic none"}).body[
            "audit_id"
        ]
        self.assertFalse(PropertyAuditExpected.objects.filter(audit_id=audit_id).exists())
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(
                audits.record_findings,
                audit_id=audit_id,
                findings=[{"assignment_id": permanent, "quantity": 1}],
            )
        self.assertEqual(raised.exception.reason_code, "ASSIGNMENT_NOT_OPEN")
        self.invoke(
            audits.record_findings,
            audit_id=audit_id,
            findings=[{"assignment_id": assignment_id, "quantity": 4}],
        )
        finding = PropertyAuditFinding.objects.get(audit_id=audit_id)
        self.assertEqual(
            (
                finding.kind,
                finding.counted_quantity,
                finding.expected_id,
                str(finding.assignment_id),
            ),
            ("UNEXPECTED", 4, None, assignment_id),
        )
        self.invoke(audits.finish_audit, audit_id=audit_id, revision=1)
        discrepancy = InventoryDiscrepancy.objects.get(source_audit_finding=finding)
        # Nothing was expected: the whole counted quantity is the difference.
        self.assertEqual((discrepancy.kind, discrepancy.quantity), ("PROPERTY_FINDING", 4))

    def test_a_quantity_not_expected_is_recorded_from_the_page(self):
        assignment_id = self.assign_quantity(4)["assignment_id"]
        audit_id = self.invoke(audits.open_audit, scope={"category": "Synthetic none"}).body[
            "audit_id"
        ]
        path = f"/inventory/property-audits/{audit_id}/"

        def call(method="get", data=None):
            factory = RequestFactory()
            if method == "post":
                request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
            else:
                request = factory.get(path)
            request.cya_user = self.admin
            with test_agency_modules({INVENTORY}):
                return audit_detail(request, audit_id=audit_id)

        self.assertContains(call(), 'name="other_assignment_id"')
        two = {"action": "record", "assignment_id": str(uuid4()), "quantity": "4"}
        self.assertEqual(
            call("post", {**two, "other_assignment_id": assignment_id}).status_code, 400
        )
        posted = call(
            "post", {"action": "record", "other_assignment_id": assignment_id, "quantity": "4"}
        )
        self.assertEqual(posted.status_code, 302)
        finding = PropertyAuditFinding.objects.get(audit_id=audit_id)
        self.assertEqual((finding.kind, finding.counted_quantity), ("UNEXPECTED", 4))
        self.assertContains(call(), "Unexpected")


class AuditPageTests(AuditCase):
    def call(self, view, user, path, method="get", data=None, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_an_audit_is_run_from_its_page(self):
        audit_id = self.open({"home_location_id": self.station})
        path = f"/inventory/property-audits/{audit_id}/"
        page = self.call(audit_detail, self.admin, path, audit_id=audit_id)
        self.assertContains(page, "A-100")
        posted = self.call(
            audit_detail,
            self.admin,
            path,
            "post",
            {"action": "record", "asset_code": "A-100", "damaged": "on"},
            audit_id=audit_id,
        )
        self.assertEqual(posted.status_code, 302)
        posted = self.call(
            audit_detail,
            self.admin,
            path,
            "post",
            {"action": "finish", "revision": "1"},
            audit_id=audit_id,
        )
        self.assertEqual(posted.status_code, 302)
        page = self.call(audit_detail, self.admin, path, audit_id=audit_id)
        self.assertContains(page, "Reconcile finding 1")
        self.assertContains(
            self.call(
                audit_list, self.admin, "/inventory/property-audits/", data={"show": "finished"}
            ),
            audit_id,
        )

    def test_a_finding_on_another_vehicle_is_recorded_from_the_page(self):
        from cya.checklists.models import Vehicle

        vehicle = Vehicle.objects.create(organization=self.org, display_name="Synthetic M9")
        audit_id = self.open({"home_location_id": self.station})
        path = f"/inventory/property-audits/{audit_id}/"
        self.assertContains(
            self.call(audit_detail, self.admin, path, audit_id=audit_id), 'name="found_vehicle_id"'
        )
        posted = self.call(
            audit_detail,
            self.admin,
            path,
            "post",
            {"action": "record", "asset_code": "A-100", "found_vehicle_id": str(vehicle.pk)},
            audit_id=audit_id,
        )
        self.assertEqual(posted.status_code, 302)
        finding = self.current(audit_id)[self.asset_id]
        self.assertEqual((finding.kind, finding.found_vehicle_id), ("WRONG_ASSIGNMENT", vehicle.pk))
        self.assertContains(
            self.call(audit_detail, self.admin, path, audit_id=audit_id), "on Synthetic M9"
        )

    def test_an_audit_and_its_entries_are_seen_only_with_property(self):
        audit_id = self.open()
        path = f"/inventory/property-audits/{audit_id}/"
        self.allow("property", self.station)
        with self.assertRaises(Http404):
            self.call(audit_detail, self.supervisor, path, audit_id=audit_id)
        station_audit = self.open({"home_location_id": self.station})
        page = self.call(
            audit_detail,
            self.supervisor,
            f"/inventory/property-audits/{station_audit}/",
            audit_id=station_audit,
        )
        self.assertContains(page, "A-100")
        # Granted at the root but denied at the second station: its entry is not shown.
        self.allow("property")
        self.deny("property", self.other_station)
        page = self.call(audit_detail, self.supervisor, path, audit_id=audit_id)
        self.assertContains(page, "A-100")
        self.assertNotContains(page, "A-101")
        self.assertEqual(
            self.call(audit_list, self.crew, "/inventory/property-audits/").status_code, 403
        )

    def finished_discrepancy(self, scope=None):
        audit_id = self.open({"home_location_id": self.station} if scope is None else scope)
        self.record(audit_id, {"asset_code": "A-100", "damaged": True})
        self.finish(audit_id)
        # A whole-agency audit also finds the unrecorded assets missing: take A-100's.
        return audit_id, InventoryDiscrepancy.objects.get(
            kind="PROPERTY_FINDING", source_audit_finding__asset_id=self.asset_id
        )

    def test_a_property_finding_discrepancy_hides_its_finding_without_property(self):
        # The finding's fields are audit records (IAZ-5): an adjust-only manager works the
        # discrepancy from its own facts; with property at the subject home it sees the finding.
        audit_id, row = self.finished_discrepancy()
        path = f"/inventory/discrepancies/{row.pk}/"
        audit_path = reverse("inventory-property-audit", args=[audit_id])
        self.allow("view_stock", self.station)
        self.allow("adjust", self.station)
        self.deny("property", None)
        page = self.call(discrepancy_detail, self.supervisor, path, discrepancy_id=str(row.pk))
        self.assertNotContains(page, "Audit finding")
        self.assertNotContains(page, "1: Damaged, asset A-100")
        self.assertNotContains(page, "Source audit")
        self.assertNotContains(page, audit_path)
        # The manager may work it, but is offered no correction link (#616).
        self.assertContains(page, 'value="note"')
        self.assertNotContains(page, 'value="correction"')
        self.assertContains(
            self.call(discrepancy_detail, self.admin, path, discrepancy_id=str(row.pk)), audit_path
        )

    def test_a_property_finding_discrepancy_shows_its_finding_with_property(self):
        audit_id, row = self.finished_discrepancy()
        path = f"/inventory/discrepancies/{row.pk}/"
        self.allow("view_stock", self.station)
        self.allow("property", self.station)
        page = self.call(discrepancy_detail, self.supervisor, path, discrepancy_id=str(row.pk))
        self.assertContains(page, "Audit finding")
        self.assertContains(page, "1: Damaged, asset A-100")

    def test_a_whole_agency_finding_is_hidden_from_a_station_only_property_viewer(self):
        # The finding's subject is at the station, but the audit's scope home is the root: a
        # viewer who may not open the audit sees none of its records (#707 review).
        audit_id, row = self.finished_discrepancy(scope={})
        path = f"/inventory/discrepancies/{row.pk}/"
        audit_path = reverse("inventory-property-audit", args=[audit_id])
        self.allow("view_stock", self.station)
        self.deny("property", None)
        self.allow("property", self.station)
        page = self.call(discrepancy_detail, self.supervisor, path, discrepancy_id=str(row.pk))
        self.assertNotContains(page, "Audit finding")
        self.assertNotContains(page, "1: Damaged, asset A-100")
        self.assertNotContains(page, "Source audit")
        self.assertNotContains(page, audit_path)
        admin_page = self.call(discrepancy_detail, self.admin, path, discrepancy_id=str(row.pk))
        self.assertContains(admin_page, "1: Damaged, asset A-100")
        self.assertContains(admin_page, audit_path)

    def test_a_correction_is_not_linked_to_a_property_finding_discrepancy(self):
        _audit_id, row = self.finished_discrepancy()
        with self.assertRaises(CommandRefused) as raised:
            self.invoke(
                discrepancies.link_discrepancy_correction,
                discrepancy_id=str(row.pk),
                revision=row.revision,
                transaction_id=str(uuid4()),
            )
        self.assertEqual(raised.exception.reason_code, "NOT_LINKABLE")
        posted = self.call(
            discrepancy_detail,
            self.admin,
            f"/inventory/discrepancies/{row.pk}/",
            "post",
            {"action": "correction", "revision": str(row.revision), "transaction_id": str(uuid4())},
            discrepancy_id=str(row.pk),
        )
        self.assertContains(posted, "not by a correction", status_code=posted.status_code)
        self.assertNotEqual(posted.status_code, 302)
        self.assertEqual(InventoryDiscrepancyEvent.objects.filter(discrepancy=row).count(), 1)

    def test_schedules_are_set_and_stopped_from_their_page(self):
        posted = self.call(
            schedule_list,
            self.admin,
            "/inventory/property-audits/schedules/",
            "post",
            {
                "action": "set",
                "home_location_id": self.station,
                "interval_unit": "WEEKS",
                "interval_count": "2",
                "anchor_on": "2026-03-01",
            },
        )
        self.assertEqual(posted.status_code, 302)
        schedule = PropertyAuditSchedule.objects.get()
        self.assertEqual((schedule.interval_unit, schedule.interval_count), ("WEEKS", 2))
        posted = self.call(
            schedule_list,
            self.admin,
            "/inventory/property-audits/schedules/",
            "post",
            {"action": "stop", "schedule_id": str(schedule.pk), "revision": "1"},
        )
        self.assertEqual(posted.status_code, 302)
        schedule.refresh_from_db()
        self.assertFalse(schedule.active)
