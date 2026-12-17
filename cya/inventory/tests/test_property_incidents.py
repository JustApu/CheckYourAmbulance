"""Property condition values and incidents (SPEC 10.13 PROP-12, 10.5 IAZ-2, IAZ-5, OQ-110;
issue #617 part A)."""

import importlib
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404
from django.test import RequestFactory

from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import assignment as assignments
from cya.inventory import conditions, incidents, recipients
from cya.inventory import property as assets
from cya.inventory.condition_views import condition_list
from cya.inventory.incident_views import incident_detail, incident_list, incident_new
from cya.inventory.models import (
    PropertyAssetEvent,
    PropertyAssignment,
    PropertyCondition,
    PropertyConditionEvent,
    PropertyIncident,
    PropertyIncidentEvent,
)
from cya.inventory.property_views import property_detail
from cya.inventory.tests.test_property import ASSET, PropertyCase
from cya.routing.modules import INVENTORY, test_agency_modules

RULES = "cya.inventory.migrations.0055_property_condition_incident_rules"


class IncidentCase(PropertyCase):
    def setUp(self):
        super().setUp()
        self.asset_id = self.add()
        self.fair = self.condition("FAIR")
        self.damaged = self.condition("DAMAGED")

    def condition(self, seed_key):
        return str(PropertyCondition.objects.get(organization=self.org, seed_key=seed_key).pk)

    def report(self, actor=None, kind="DAMAGE", description="Synthetic crack", **subject):
        if not subject:
            subject = {"asset_id": self.asset_id}
        return self.invoke(
            incidents.report_incident, actor, kind=kind, description=description, **subject
        ).body["incident_id"]

    def report_refused(self, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.report(actor, **kwargs)
        return raised.exception.reason_code

    def resolve(self, incident_id, outcome, actor=None, **kwargs):
        revision = PropertyIncident.objects.get(pk=incident_id).revision
        return self.invoke(
            incidents.resolve_incident,
            actor,
            incident_id=incident_id,
            revision=revision,
            outcome=outcome,
            **kwargs,
        )

    def resolve_refused(self, incident_id, outcome, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.resolve(incident_id, outcome, actor, **kwargs)
        return raised.exception.reason_code

    def mine(self, user):
        """A recipient record linked to ``user``."""
        return self.invoke(
            recipients.create_recipient,
            values={"name": f"Synthetic {user.pk}", "kind": "PERSON", "external": False},
            user_id=str(user.pk),
        ).body["recipient_id"]

    def assign_to(self, recipient_id, asset_id=None, **kwargs):
        kwargs.setdefault("kind", "INDEFINITE")
        return self.change(
            assignments.assign,
            asset_id or self.asset_id,
            assignee_kind="RECIPIENT",
            assignee_id=recipient_id,
            **kwargs,
        ).body["assignment_id"]

    def returned(self, assignment_id, **kwargs):
        revision = assignments.latest_event(
            PropertyAssignment.objects.get(pk=assignment_id)
        ).sequence
        return self.invoke(
            assignments.return_assignment,
            assignment_id=assignment_id,
            revision=revision,
            **kwargs,
        )


class ConditionValueTests(IncidentCase):
    def test_the_four_defaults_are_seeded_once_without_events(self):
        self.assertEqual(
            set(
                PropertyCondition.objects.filter(organization=self.org).values_list(
                    "seed_key", flat=True
                )
            ),
            {"GOOD", "FAIR", "DAMAGED", "UNSERVICEABLE"},
        )
        self.assertEqual(conditions.ensure_default_conditions(self.org.pk), 0)
        self.assertFalse(PropertyConditionEvent.objects.exists())

    def test_values_are_added_renamed_deactivated_and_never_deleted(self):
        added = self.invoke(
            conditions.create_condition, values={"name": "Needs cleaning", "sort_order": "50"}
        ).body["condition_id"]
        row = PropertyCondition.objects.get(pk=added)
        self.assertEqual(
            (row.name, row.sort_order, row.active, row.revision), ("Needs cleaning", 50, True, 1)
        )
        self.assertTrue(
            AuditEvent.objects.filter(target_type="PROPERTY_CONDITION", target_id=added).exists()
        )
        self.invoke(conditions.set_condition_active, condition_id=added, revision=1, active=False)
        row.refresh_from_db()
        self.assertEqual((row.active, row.revision), (False, 2))
        self.assertEqual(
            list(
                PropertyConditionEvent.objects.filter(condition_id=added)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["CREATED", "DEACTIVATED"],
        )
        with self.assertRaisesRegex(DatabaseError, "never deleted"):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute("DELETE FROM property_condition WHERE id=%s", [added])
        # An inactive value is not offered and cannot be recorded.
        self.assertNotIn(added, [str(c.pk) for c in conditions.active_conditions(self.org.pk)])
        self.assertEqual(
            self.refused(assets.set_condition, self.asset_id, condition_id=added),
            "INVALID_CONDITION",
        )

    def test_the_settings_page_needs_inventory_settings_at_the_root(self):
        request = RequestFactory().get("/inventory/property-conditions/")
        request.cya_user = self.crew
        with test_agency_modules({INVENTORY}):
            self.assertEqual(condition_list(request).status_code, 403)
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            page = condition_list(request)
        self.assertContains(page, "Unserviceable")


class AssetConditionTests(IncidentCase):
    def test_the_condition_is_recorded_by_its_own_event(self):
        self.change(assets.set_condition, self.asset_id, condition_id=self.fair)
        self.assertEqual(str(self.row(self.asset_id).condition_id), self.fair)
        self.assertEqual(self.events(self.asset_id)[-1], "CONDITION_CHANGED")
        self.assertEqual(
            self.refused(assets.set_condition, self.asset_id, condition_id=self.fair), "NO_CHANGE"
        )
        self.assertEqual(
            self.refused(assets.set_condition, self.asset_id, condition_id=None),
            "INVALID_CONDITION",
        )

    def test_a_move_an_issue_and_a_return_may_record_the_condition(self):
        self.change(
            assets.move_asset,
            self.asset_id,
            location_id=self.other_station,
            condition_id=self.fair,
        )
        self.assertEqual(self.events(self.asset_id)[-2:], ["MOVED", "CONDITION_CHANGED"])
        assignment_id = self.assign_to(self.person, condition_id=self.good)
        self.assertEqual(self.events(self.asset_id)[-2:], ["CUSTODY_CHANGED", "CONDITION_CHANGED"])
        self.returned(assignment_id, condition_id=self.damaged)
        row = self.row(self.asset_id)
        self.assertEqual(str(row.condition_id), self.damaged)
        events = PropertyAssetEvent.objects.filter(
            asset_id=self.asset_id, event_type="CONDITION_CHANGED"
        )
        self.assertEqual(events.count(), 3)
        self.assertEqual(
            AuditEvent.objects.get(action="PROPERTY_ASSIGNMENT_RETURN").outcome, "SUCCEEDED"
        )

    def test_the_database_binds_the_condition_to_its_event(self):
        with self.assertRaises(DatabaseError):
            with transaction.atomic(), connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE property_asset SET condition_id=%s WHERE id=%s",
                    [self.fair, self.asset_id],
                )
        # A status command cannot carry a condition change.
        template = PropertyAssetEvent.objects.get(asset_id=self.asset_id)
        receipt = CommandReceipt.objects.get(
            pk=self.receipt_for(self.asset_id, "PROPERTY_ASSET_STATUS")
        )
        fields = {
            field.attname: getattr(template, field.attname)
            for field in PropertyAssetEvent._meta.concrete_fields
            if field.attname != "id"
        }
        fields.update(
            command_id=receipt.pk,
            recorded_at=receipt.recorded_at,
            sequence=2,
            event_type="CONDITION_CHANGED",
            condition_id=self.fair,
            snapshot={**template.snapshot, "revision": 2},
        )
        with self.assertRaisesRegex(DatabaseError, "attribution"):
            with transaction.atomic():
                PropertyAssetEvent.objects.create(**fields)

    def test_the_status_command_never_retires_even_if_the_check_were_skipped(self):
        with mock.patch.object(assets, "SETTABLE_STATUSES", (*assets.SETTABLE_STATUSES, "RETIRED")):
            with self.assertRaisesRegex(DatabaseError, "incident resolution"):
                self.change(assets.set_status, self.asset_id, status="RETIRED", reason="Synthetic")
        self.assertEqual(self.row(self.asset_id).status, "IN_SERVICE")


class IncidentCommandTests(IncidentCase):
    def test_a_report_and_a_write_off_are_audited_and_close_the_asset(self):
        incident_id = self.report(condition_id=self.damaged)
        row = PropertyIncident.objects.get(pk=incident_id)
        self.assertEqual((row.status, row.revision, row.kind), ("OPEN", 1, "DAMAGE"))
        self.assertEqual(str(row.reported_condition_id), self.damaged)
        self.assertEqual(
            list(
                PropertyIncidentEvent.objects.filter(incident=row).values_list(
                    "event_type", flat=True
                )
            ),
            ["REPORTED"],
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                target_type="PROPERTY_INCIDENT", target_id=incident_id, outcome="SUCCEEDED"
            ).exists()
        )
        self.assertEqual(self.resolve_refused(incident_id, "WRITTEN_OFF"), "REASON_REQUIRED")
        self.resolve(incident_id, "WRITTEN_OFF", reason="Synthetic beyond repair")
        row.refresh_from_db()
        self.assertEqual((row.status, row.outcome, row.revision), ("RESOLVED", "WRITTEN_OFF", 2))
        asset = self.row(self.asset_id)
        self.assertEqual(asset.status, "WRITTEN_OFF")
        change = PropertyAssetEvent.objects.get(asset_id=self.asset_id, event_type="STATUS_CHANGED")
        self.assertEqual(change.reason, "Synthetic beyond repair")
        self.assertEqual(
            self.resolve_refused(incident_id, "RECORDED", reason="x"), "INCIDENT_RESOLVED"
        )
        self.assertEqual(self.report_refused(), "ASSET_CLOSED")

    def test_only_a_loss_is_recovered_and_back_in_the_status_chosen(self):
        damage = self.report()
        self.assertEqual(
            self.resolve_refused(damage, "RECOVERED", recovered_status="IN_SERVICE"),
            "RECOVERY_NEEDS_LOSS",
        )
        self.resolve(damage, "UNAVAILABLE")
        self.assertEqual(self.row(self.asset_id).status, "OUT_OF_SERVICE")
        loss = self.report(kind="LOSS", description="Synthetic left at scene")
        self.assertEqual(self.resolve_refused(loss, "RECOVERED"), "INVALID_RECOVERED_STATUS")
        self.resolve(loss, "RECOVERED", recovered_status="IN_SERVICE")
        self.assertEqual(self.row(self.asset_id).status, "IN_SERVICE")

    def test_a_permanent_issue_is_recorded_only(self):
        self.assign_to(self.person, kind="PERMANENT")
        incident_id = self.report()
        row = PropertyIncident.objects.get(pk=incident_id)
        self.assertEqual(incidents.outcomes_for(row), ("RECORDED",))
        self.assertEqual(self.resolve_refused(incident_id, "AVAILABLE"), "OUTCOME_NOT_ALLOWED")
        self.assertEqual(self.resolve_refused(incident_id, "RECORDED"), "REASON_REQUIRED")
        self.resolve(incident_id, "RECORDED", reason="Synthetic noted")
        self.assertEqual(self.row(self.asset_id).status, "PERMANENTLY_ISSUED")

    def test_the_holder_reports_without_a_grant_but_resolves_nothing(self):
        mine = self.mine(self.crew)
        assignment_id = self.assign_to(mine)
        self.assertEqual(self.report_refused(self.crew, description=" "), "DESCRIPTION_REQUIRED")
        incident_id = self.report(self.crew, kind="LOSS", assignment_id=assignment_id)
        self.assertEqual(str(PropertyIncident.objects.get(pk=incident_id).asset_id), self.asset_id)
        with self.assertRaises(CommandDenied):
            self.resolve(incident_id, "RECORDED", self.crew, reason="Synthetic")
        with self.assertRaises(CommandDenied):
            self.report(self.crew)
        self.returned(assignment_id)
        self.assertEqual(
            self.report_refused(self.crew, assignment_id=assignment_id), "ASSIGNMENT_RETURNED"
        )
        self.assertEqual(
            self.report_refused(asset_id=self.asset_id, assignment_id=assignment_id),
            "INVALID_SUBJECT",
        )

    def test_the_database_keeps_reports_and_history_fixed(self):
        incident_id = self.report()
        for sql in (
            "UPDATE property_incident SET description='Forged' WHERE id=%s",
            "UPDATE property_incident SET status='RESOLVED', revision=2 WHERE id=%s",
            "DELETE FROM property_incident WHERE id=%s",
            "UPDATE property_incident_event SET sequence=5 WHERE incident_id=%s",
            "DELETE FROM property_incident_event WHERE incident_id=%s",
        ):
            with self.subTest(sql=sql), self.assertRaises(DatabaseError):
                with transaction.atomic(), connection.cursor() as cursor:
                    cursor.execute(sql, [incident_id])
        self.assertEqual(
            PropertyIncident.objects.get(pk=incident_id).description, "Synthetic crack"
        )
        # An incident is inserted only by its command.
        row = PropertyIncident.objects.get(pk=incident_id)
        with self.assertRaisesRegex(DatabaseError, "reported by its command"):
            with transaction.atomic():
                PropertyIncident.objects.create(
                    organization_id=self.org.pk,
                    asset_id=self.asset_id,
                    kind="DAMAGE",
                    description="Forged",
                    reported_by=self.admin,
                    reported_at=row.reported_at,
                )

    def test_the_reverse_guard_refuses_while_incidents_exist(self):
        from django.apps import apps as live_apps

        rules = importlib.import_module(RULES)
        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_incident_rows(live_apps, editor)
        self.report()
        with self.assertRaisesRegex(RuntimeError, "property_incident"):
            rules.refuse_reverse_with_incident_rows(live_apps, editor)


class IncidentPageTests(IncidentCase):
    def call(self, view, user, path, method="get", data=None, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_the_holder_reports_from_my_property_and_sees_only_their_own(self):
        mine = self.mine(self.crew)
        assignment_id = self.assign_to(mine)
        other_asset = self.add(values={"asset_tag": "OTHER-1"})
        self.report(asset_id=other_asset)
        path = "/inventory/incidents/new/"
        page = self.call(incident_new, self.crew, path, data={"assignment": assignment_id})
        self.assertContains(page, ASSET["asset_tag"])
        with self.assertRaises(Http404):
            self.call(incident_new, self.crew, path, data={"asset": other_asset})
        response = self.call(
            incident_new,
            self.crew,
            path,
            method="post",
            data={"assignment_id": assignment_id, "kind": "LOSS", "description": "Synthetic"},
        )
        self.assertEqual(response.status_code, 302)
        own = PropertyIncident.objects.get(reported_by=self.crew)
        listing = self.call(incident_list, self.crew, "/inventory/incidents/")
        self.assertContains(listing, ASSET["asset_tag"])
        self.assertNotContains(listing, "OTHER-1")
        detail = self.call(
            incident_detail, self.crew, f"/inventory/incidents/{own.pk}/", incident_id=str(own.pk)
        )
        self.assertNotContains(detail, 'value="resolve"')
        other = PropertyIncident.objects.get(asset_id=other_asset)
        with self.assertRaises(Http404):
            self.call(
                incident_detail,
                self.crew,
                f"/inventory/incidents/{other.pk}/",
                incident_id=str(other.pk),
            )
        refused = self.call(
            incident_detail,
            self.crew,
            f"/inventory/incidents/{own.pk}/",
            method="post",
            data={"action": "resolve", "revision": "1", "outcome": "RECORDED", "reason": "x"},
            incident_id=str(own.pk),
        )
        self.assertEqual(refused.status_code, 403)

    def test_staff_report_from_the_asset_page_and_resolve(self):
        asset_page = self.call(
            property_detail,
            self.admin,
            f"/inventory/property/{self.asset_id}/",
            asset_id=self.asset_id,
        )
        self.assertContains(asset_page, f"/inventory/incidents/new/?asset={self.asset_id}")
        incident_id = self.report()
        path = f"/inventory/incidents/{incident_id}/"
        detail = self.call(incident_detail, self.admin, path, incident_id=incident_id)
        self.assertContains(detail, 'value="RETIRED"')
        self.assertNotContains(detail, 'value="RECOVERED"')
        response = self.call(
            incident_detail,
            self.admin,
            path,
            method="post",
            data={
                "action": "resolve",
                "revision": "1",
                "outcome": "RETIRED",
                "reason": "Synthetic end of life",
            },
            incident_id=incident_id,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.row(self.asset_id).status, "RETIRED")
        asset_page = self.call(
            property_detail,
            self.admin,
            f"/inventory/property/{self.asset_id}/",
            asset_id=self.asset_id,
        )
        self.assertNotContains(asset_page, "/inventory/incidents/new/")
        self.assertContains(asset_page, f"/inventory/incidents/{incident_id}/")
