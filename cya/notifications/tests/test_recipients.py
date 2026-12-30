"""The documented default recipients and notify() (issue 14; SPEC 13 NOT-1, NOT-3, NOT-5)."""

import json
from types import SimpleNamespace
from unittest import mock
from uuid import uuid4

from cya.core.audit_commands import Plan
from cya.notifications import commands as notification_commands
from cya.notifications import recipients, views
from cya.notifications.models import RECIPIENT_KINDS, NotificationOutbox
from cya.notifications.rules import NotificationError
from cya.notifications.tests.support import NotificationCase
from cya.routing.modules import VEHICLE_MAINTENANCE, test_agency_modules
from cya.testing.installed import requires_module


class DefaultsTests(NotificationCase):
    def test_the_shipped_file_is_valid_and_matches_the_owner_decisions(self):
        defaults = recipients.defaults()
        expected = {
            "deficiency.assigned": ["ASSIGNEE"],
            "deficiency.reopened_verification_added": ["ASSIGNEE"],
            "deficiency.reopened_verification_invalidated": ["ASSIGNEE", "SUPERVISORS"],
            "deficiency.reopened_by_administrator": ["ASSIGNEE", "REPORTER"],
            "deficiency.reopened_reported_in_error": ["SUPERVISORS"],
            "deficiency.correction_notice": ["SUPERVISORS"],
            "deficiency.extension_requested": ["SUPERVISORS"],
            "deficiency.extension_decided": ["REQUESTER", "ASSIGNEE"],
            "deficiency.deadline_overdue": ["ASSIGNEE", "SUPERVISORS"],
            "deficiency.administrator_closed": ["ASSIGNEE", "REPORTER"],
            "check.supervisor_completion_voided": ["SUPERVISORS"],
            "vehicle.status_changed": ["SUPERVISORS", "ADMINISTRATORS"],
            "vehicle.status_change_requested": ["SUPERVISORS"],
            "vehicle.status_request_decided": ["REQUESTER"],
            "session.reopened": ["PARTICIPANTS"],
            # Owner decisions of 2026-11-18 (issue #202, SPEC 15.4 ASG-7).
            "deficiency.reported": ["VEHICLE_CREW", "SUPERVISORS"],
            "vehicle.check_due": ["VEHICLE_CREW"],
            # SPEC 18.0.0 AEX-4 (issue #609).
            "vehicle.expiration_warning": ["VEHICLE_CREW", "SUPERVISORS"],
            "maintenance.vehicle_rule_due": [],
            "maintenance.equipment_rule_due": [],
            # SPEC 19.0.0 MAL-1 (issue #813).
            "maintenance.vehicle_contract_expiry": [],
            "maintenance.equipment_contract_expiry": [],
            # SPEC 22.0.0 MAL-1 (issue #843).
            "maintenance.equipment_check_alert": [],
            # SPEC 22.0.0 EQC-11 and MAZ-6 (issue #836): those of a vehicle's problem, without a crew.
            "equipment_problem.reported": ["SUPERVISORS"],
            "equipment_problem.assigned": ["ASSIGNEE"],
            "equipment_problem.extension_requested": ["SUPERVISORS"],
            "equipment_problem.extension_decided": ["REQUESTER", "ASSIGNEE"],
            "equipment_problem.deadline_overdue": ["ASSIGNEE", "SUPERVISORS"],
            "equipment_problem.administrator_closed": ["ASSIGNEE", "REPORTER"],
            "equipment_problem.reopened_by_administrator": ["ASSIGNEE", "REPORTER"],
            # SPEC 22.0.0 NOT-9 (issue #841): that of a vehicle.
            "equipment_asset.status_changed": ["SUPERVISORS", "ADMINISTRATORS"],
            "vehicle_assignment.changed": ["PERSON"],
            "vehicle_assignment.moved_off": [],
            # SPEC 18.0.0 KAUD-9 (issue #608).
            "seal_audit.selected": ["VEHICLE_CREW", "SUPERVISORS"],
            "seal_audit.fulfilled": ["SUPERVISORS"],
            # SPEC IRP-1, NOT-6 (issue #602): the inventory and accountable-property events.
            "inventory.discrepancy_opened": ["LOCATION_PERMISSION"],
            "inventory.discrepancy_assigned": ["LOCATION_PERMISSION"],
            "inventory.count_opened": ["LOCATION_PERMISSION"],
            "inventory.count_awaiting_review": ["LOCATION_PERMISSION"],
            "inventory.hold_placed": ["LOCATION_PERMISSION"],
            "inventory.hold_released": ["LOCATION_PERMISSION"],
            "inventory.transfer_dispatched": ["LOCATION_PERMISSION"],
            "inventory.transfer_received_short": ["LOCATION_PERMISSION"],
            "inventory.asset_assigned": ["LOCATION_PERMISSION"],
            "inventory.assignment_returned": ["LOCATION_PERMISSION"],
            "inventory.incident_reported": ["LOCATION_PERMISSION"],
            "inventory.incident_resolved": ["LOCATION_PERMISSION"],
            "inventory.stock_below_minimum": ["LOCATION_PERMISSION"],
            "inventory.stock_above_maximum": ["LOCATION_PERMISSION"],
            "inventory.expiry_warning": ["LOCATION_PERMISSION"],
            "inventory.stock_expired": ["LOCATION_PERMISSION"],
            "inventory.property_audit_due": ["LOCATION_PERMISSION"],
            "inventory.property_audit_overdue": ["LOCATION_PERMISSION"],
            # SPEC 18.0.0 PROP-7, PROP-8 (issue #614): the holder is asked.
            "inventory.property_confirmation_requested": ["ASSIGNEE", "LOCATION_PERMISSION"],
            "inventory.property_confirmation_reminder": ["ASSIGNEE", "LOCATION_PERMISSION"],
            "inventory.property_confirmation_missed": ["ASSIGNEE", "LOCATION_PERMISSION"],
        }
        self.assertEqual({event: list(d) for event, (_a, d) in defaults.items()}, expected)
        for available, _default in defaults.values():
            self.assertLessEqual(set(available), set(RECIPIENT_KINDS))

    @requires_module("vehicle_maintenance")
    def test_maintenance_alert_is_email_only_and_fixed_daily(self):
        event = "maintenance.vehicle_rule_due"
        self.assertEqual(recipients.available_channels(event), ("EMAIL",))
        self.assertTrue(recipients.fixed_daily(event))
        self.assertFalse(recipients.digestible(event))
        self.assertFalse(recipients.accepts_targets(event))
        with test_agency_modules({VEHICLE_MAINTENANCE}, agency_id=str(self.org.pk)):
            settings = [row for row in views._rows(self.crew) if row["event_type"] == event]
        self.assertEqual([row["channel"] for row in settings], ["EMAIL"])
        self.assertFalse(settings[0]["digestible"])

    @requires_module("equipment_maintenance")
    def test_equipment_maintenance_alert_is_email_only_and_fixed_daily(self):
        event = "maintenance.equipment_rule_due"
        self.assertEqual(recipients.available_channels(event), ("EMAIL",))
        self.assertTrue(recipients.fixed_daily(event))
        self.assertFalse(recipients.digestible(event))
        self.assertFalse(recipients.accepts_targets(event))
        self.assertEqual(recipients.digest_fields(event), ("asset_name", "rule_name", "state"))

    def test_a_malformed_defaults_file_is_refused(self):
        good = json.loads(recipients.DEFAULTS_FILE.read_text(encoding="utf-8"))
        bad_files = [
            {**good, "schema_version": 2},
            {"schema_version": 1, "events": []},
            {"schema_version": 1, "events": {"BAD": {"available": [], "default": []}}},
            {"schema_version": 1, "events": {"a.b": {"available": ["X"], "default": []}}},
            {
                "schema_version": 1,
                "events": {"a.b": {"available": ["ASSIGNEE"], "default": ["REPORTER"]}},
            },
        ]
        for data in bad_files:
            recipients.defaults.cache_clear()
            try:
                with (
                    self.subTest(data=data),
                    mock.patch.object(
                        type(recipients.DEFAULTS_FILE), "read_text", return_value=json.dumps(data)
                    ),
                    self.assertRaises(ValueError),
                ):
                    recipients.defaults()
            finally:
                recipients.defaults.cache_clear()


class NotifyTests(NotificationCase):
    def run_notify(self, **people):
        outcome = {}

        def build(current):
            def apply(receipt, current_actor):
                outcome["rows"] = recipients.notify(
                    receipt,
                    event_type="vehicle.status_request_decided",
                    source_event_type="status_request",
                    source_event_id=str(uuid4()),
                    deep_link="/status/",
                    payload={"vehicle_id": "synthetic"},
                    actor_user_id=str(self.supervisor.pk),
                    **people,
                )

            return Plan(response_body={"code": "SAVED"}, apply=apply)

        notification_commands._execute(
            command_type="NOTIFICATION_TEST_EMIT",
            request={"people": sorted(people)},
            build=build,
            **self.context(self.supervisor),
        )
        return outcome["rows"]

    def test_named_people_are_resolved_skipping_the_actor_and_nobody_writes_nothing(self):
        self.assertEqual(self.run_notify(), [])
        self.assertEqual(self.run_notify(requester_id=str(self.supervisor.pk)), [])
        rows = self.run_notify(requester_id=str(self.crew.pk))
        self.assertEqual(
            {(r.recipient_user_id, r.channel) for r in rows},
            {
                (self.crew.pk, "IN_APP"),
                (self.crew.pk, "EMAIL"),
            },
        )
        self.assertEqual(NotificationOutbox.objects.count(), 2)

    def test_notify_outside_a_command_transaction_is_refused(self):
        receipt = SimpleNamespace(organization_id=str(self.org.pk))
        with self.assertRaises(RuntimeError):
            recipients.notify(
                receipt,
                event_type="vehicle.status_request_decided",
                source_event_type="status_request",
                source_event_id=str(uuid4()),
                deep_link="/status/",
                payload={},
                requester_id=str(self.crew.pk),
            )
        with self.assertRaises(NotificationError):
            recipients.notify(
                receipt,
                event_type="vehicle.unknown",
                source_event_type="status_request",
                source_event_id=str(uuid4()),
                deep_link="/status/",
                payload={},
            )
