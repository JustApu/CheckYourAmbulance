"""Property condition values and incidents (SPEC 10.13 PROP-12, 10.5 IAZ-2, IAZ-5, OQ-110;
issue #617 part A)."""

import importlib
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.http import Http404, QueryDict
from django.test import RequestFactory

from cya.accounts.models import Organization, User
from cya.authorization.persistence import digest
from cya.authorization.roles import grant_initial_crew
from cya.checklists.tests.support import ids
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.models import AuditEvent, CommandReceipt
from cya.inventory import assignment as assignments
from cya.inventory import conditions, incidents, property_views, recipients
from cya.inventory import property as assets
from cya.inventory.condition_views import condition_list
from cya.inventory.grants import set_inventory_grant
from cya.inventory.incident_views import incident_detail, incident_list, incident_new
from cya.inventory.models import (
    CatalogItem,
    LedgerTransaction,
    PropertyAssetEvent,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyCondition,
    PropertyConditionEvent,
    PropertyIncident,
    PropertyIncidentEvent,
    StorageLocation,
)
from cya.inventory.property_views import property_detail
from cya.inventory.tests.route_fixtures import report_incident
from cya.inventory.tests.test_property import ASSET, PropertyCase
from cya.inventory.tests.test_property_quantities import QuantityCase
from cya.routing.modules import INVENTORY, test_agency_modules
from cya.testing.assignments import record_assignment
from cya.testing.property import record_asset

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
        # The asset is the default subject; other keyword arguments (a condition) go with it.
        if "asset_id" not in subject and "assignment_id" not in subject:
            subject = {"asset_id": self.asset_id, **subject}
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

    def test_a_create_or_move_without_a_condition_keeps_its_earlier_request_digest(self):
        # A retry of an operation recorded before PROP-12 still replays (Codex, PR #697).
        created = CommandReceipt.objects.get(command_type="PROPERTY_ASSET_CREATE")
        values = {key: None if value is None else str(value) for key, value in ASSET.items()}
        self.assertEqual(
            created.request_digest,
            digest(
                {
                    "item_id": self.item_id,
                    "variant_id": None,
                    "home_location_id": self.station,
                    "location_id": None,
                    "values": values,
                    "acquisition_cost": None,
                }
            ),
        )
        self.change(assets.move_asset, self.asset_id, location_id=self.other_station)
        moved = CommandReceipt.objects.get(command_type="PROPERTY_ASSET_MOVE")
        self.assertEqual(
            moved.request_digest,
            digest({"asset_id": self.asset_id, "revision": 1, "location_id": self.other_station}),
        )

    def legacy(self, command, operation_id, **kwargs):
        context = {**self.context(), "operation_id": operation_id}
        with test_agency_modules({INVENTORY}):
            return command(**kwargs, **context)

    def test_a_retried_form_from_before_prop_12_replays_and_a_new_one_keeps_no_text(self):
        # The old form posted a free-text condition with every create and update (Codex, PR #697).
        create = {"item_id": self.item_id, "home_location_id": self.station}
        accepting = mock.patch.object(
            assets,
            "_values",
            side_effect=lambda values, real=assets._values: real(
                {k: v for k, v in values.items() if k != "condition"}
            ),
        )
        for command, kwargs, key in (
            (assets.create_asset, create, "asset_tag"),
            (assets.update_asset, {"asset_id": self.asset_id}, "make"),
        ):
            with self.subTest(command=command.__name__):
                if "asset_id" in kwargs:
                    kwargs = {**kwargs, "revision": self.row(self.asset_id).revision}
                values = {**ASSET, key: f"Legacy {command.__name__}", "condition": "Scuffed"}
                operation_id = str(uuid4())
                # The first attempt is recorded as the command took it before PROP-12.
                with accepting:
                    first = self.legacy(command, operation_id, values=values, **kwargs)
                retried = self.legacy(command, operation_id, values=values, **kwargs)
                self.assertFalse(retried.operation_reused)
                self.assertEqual(retried.body, first.body)
                receipt = CommandReceipt.objects.get(operation_id=operation_id)
                self.assertEqual(
                    receipt.request_digest,
                    digest(
                        {
                            **kwargs,
                            "values": values,
                            **(
                                {"variant_id": None, "location_id": None, "acquisition_cost": None}
                                if "item_id" in kwargs
                                else {}
                            ),
                        }
                    ),
                )
                # A new write never drops the text; an empty field is the form left blank.
                kwargs = (
                    {**kwargs, "revision": self.row(self.asset_id).revision}
                    if "asset_id" in kwargs
                    else kwargs
                )
                with self.assertRaises(CommandRefused) as raised:
                    self.legacy(command, str(uuid4()), values={**values, key: "New"}, **kwargs)
                self.assertEqual(raised.exception.reason_code, "CONDITION_FIELD_RETIRED")
                blank = {**values, key: "Blank", "condition": ""}
                self.legacy(command, str(uuid4()), values=blank, **kwargs)
        self.assertIsNone(self.row(self.asset_id).condition_id)

    def test_the_form_sends_the_old_condition_field_only_when_posted(self):
        old = QueryDict(mutable=True)
        old.update({**ASSET, "condition": "Scuffed"})
        self.assertEqual(property_views._values(old)["condition"], "Scuffed")
        new = QueryDict(mutable=True)
        new.update(ASSET)
        self.assertNotIn("condition", property_views._values(new))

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

    def test_the_recipient_reports_on_their_own_permanent_issue_without_a_grant(self):
        mine = self.mine(self.crew)
        assignment_id = self.assign_to(mine, kind="PERMANENT")
        incident_id = self.report(self.crew, assignment_id=assignment_id)
        row = PropertyIncident.objects.get(pk=incident_id)
        self.assertEqual(
            (str(row.asset_id), str(row.assignment_id)), (self.asset_id, assignment_id)
        )
        self.assertEqual(incidents.outcomes_for(row), ("RECORDED",))
        with self.assertRaises(CommandDenied):
            self.resolve(incident_id, "RECORDED", self.crew, reason="Synthetic")
        self.resolve(incident_id, "RECORDED", reason="Synthetic noted")
        # Recorded only: the issue stays as it was (OQ-110).
        self.assertEqual(self.row(self.asset_id).status, "PERMANENTLY_ISSUED")
        assignment = PropertyAssignment.objects.get(pk=assignment_id)
        self.assertFalse(assignments.is_closed(assignments.latest_event(assignment)))

    def test_staff_report_and_resolve_only_where_property_is_granted(self):
        # The asset's home is self.station; a grant at another location does not reach it.
        self.allow("property", self.other_station)
        with self.assertRaises(CommandDenied):
            self.report(self.supervisor)
        incident_id = self.report()
        with self.assertRaises(CommandDenied):
            self.resolve(incident_id, "AVAILABLE", self.supervisor)
        # A grant at the home location reaches it.
        self.allow("property", self.station)
        own = self.report(self.supervisor, description="Synthetic scuff")
        self.resolve(own, "AVAILABLE", self.supervisor)
        # An explicit deny at the home location outweighs an allow at the root.
        self.allow("property")
        with test_agency_modules({INVENTORY}):
            set_inventory_grant(
                built_in_role="SUPERVISOR",
                permission="property",
                location_id=self.station,
                effect="DENY",
                **self.context(self.admin),
            )
        with self.assertRaises(CommandDenied):
            self.report(self.supervisor)
        with self.assertRaises(CommandDenied):
            self.resolve(incident_id, "AVAILABLE", self.supervisor)
        self.assertEqual(PropertyIncident.objects.get(pk=incident_id).status, "OPEN")
        self.assertEqual(PropertyIncident.objects.count(), 2)

    def test_two_resolutions_at_one_revision_have_one_winner(self):
        self.allow("property", self.station)
        incident_id = self.report()

        def resolve(choice):
            outcome, actor = choice
            try:
                return self.invoke(
                    incidents.resolve_incident,
                    actor,
                    incident_id=incident_id,
                    revision=1,
                    outcome=outcome,
                )
            except CommandRefused as error:
                return error
            finally:
                connection.close()

        choices = (("AVAILABLE", self.admin), ("UNAVAILABLE", self.supervisor))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(resolve, choices))
        refused = [result for result in results if isinstance(result, CommandRefused)]
        self.assertEqual(len(refused), 1)
        self.assertIn(refused[0].reason_code, {"INCIDENT_RESOLVED", "STALE_REVISION"})
        winner = next(
            choice[0]
            for choice, result in zip(choices, results, strict=True)
            if not isinstance(result, CommandRefused)
        )
        row = PropertyIncident.objects.get(pk=incident_id)
        self.assertEqual((row.status, row.outcome, row.revision), ("RESOLVED", winner, 2))
        self.assertEqual(
            list(
                PropertyIncidentEvent.objects.filter(incident=row)
                .order_by("sequence")
                .values_list("event_type", flat=True)
            ),
            ["REPORTED", "RESOLVED"],
        )
        expected = "IN_SERVICE" if winner == "AVAILABLE" else "OUT_OF_SERVICE"
        self.assertEqual(self.row(self.asset_id).status, expected)
        self.assertEqual(
            PropertyAssetEvent.objects.filter(
                asset_id=self.asset_id, event_type="STATUS_CHANGED"
            ).count(),
            0 if expected == "IN_SERVICE" else 1,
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


class IncidentTenantTests(IncidentCase):
    """Another agency's asset, assignment, incident and condition are not found (IAZ-5)."""

    def setUp(self):
        super().setUp()
        self.other = Organization.objects.create(name="Synthetic other agency", station_zone="UTC")
        stranger = User.objects.create(
            organization=self.other,
            idp_issuer="https://accounts.google.com",
            idp_subject="stranger",
            email="stranger@example.test",
            display_name="User stranger",
        )
        with transaction.atomic():
            grant_initial_crew(user=stranger, command_id=str(uuid4()))
        conditions.ensure_default_conditions(self.other.pk)
        home = StorageLocation.objects.create(organization=self.other, name="Synthetic far bay")
        item = CatalogItem.objects.create(
            organization=self.other,
            internal_id="FAR-AED-1",
            name="Synthetic far monitor",
            base_unit="each",
            kind="INVENTORY",
            tracking_mode="INDIVIDUAL",
            lot_policy="NOT_TRACKED",
            expiry_policy="NOT_TRACKED",
        )
        asset = record_asset(
            organization=self.other, user=stranger, asset_tag="FAR-1", item=item, home_location=home
        )
        self.foreign_asset = str(asset.pk)
        self.foreign_assignment = str(
            record_assignment(organization=self.other, user=stranger, asset=asset, location=home).pk
        )
        with test_agency_modules({INVENTORY}, agency_id=str(self.other.pk)):
            self.foreign_incident = report_incident(
                {"organization_id": str(self.other.pk), "actor_id": str(stranger.pk), **ids()},
                self.foreign_asset,
                "Synthetic far crack",
            )
        self.foreign_condition = str(
            PropertyCondition.objects.get(organization=self.other, seed_key="DAMAGED").pk
        )

    def foreign_rows(self):
        return (
            list(
                PropertyIncident.objects.filter(organization=self.other).values_list(
                    "pk", "status", "revision"
                )
            ),
            PropertyIncidentEvent.objects.filter(incident__organization=self.other).count(),
            list(
                PropertyCondition.objects.filter(organization=self.other).values_list(
                    "pk", "name", "active"
                )
            ),
        )

    def test_another_agencys_records_are_refused_and_nothing_is_written(self):
        before = self.foreign_rows()
        own = PropertyIncident.objects.filter(organization=self.org).count()
        condition = self.row(self.asset_id).condition_id
        self.assertEqual(self.report_refused(asset_id=self.foreign_asset), "ASSET_NOT_FOUND")
        self.assertEqual(
            self.report_refused(assignment_id=self.foreign_assignment), "ASSIGNMENT_NOT_FOUND"
        )
        self.assertEqual(
            self.report_refused(condition_id=self.foreign_condition), "INVALID_CONDITION"
        )
        self.assertEqual(
            self.resolve_refused(self.foreign_incident, "RECORDED", reason="Synthetic"),
            "INCIDENT_NOT_FOUND",
        )
        self.assertEqual(
            self.refused(assets.set_condition, self.asset_id, condition_id=self.foreign_condition),
            "INVALID_CONDITION",
        )
        self.assertEqual(self.foreign_rows(), before)
        self.assertEqual(PropertyIncident.objects.filter(organization=self.org).count(), own)
        self.assertEqual(self.row(self.asset_id).condition_id, condition)
        request = RequestFactory().get(f"/inventory/incidents/{self.foreign_incident}/")
        request.cya_user = self.admin
        with test_agency_modules({INVENTORY}), self.assertRaises(Http404):
            incident_detail(request, incident_id=self.foreign_incident)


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

    def test_history_shows_each_condition_value_by_its_name_at_the_time(self):
        # PROP-12: renaming a value leaves the history it was recorded in as it was.
        self.change(assets.set_condition, self.asset_id, condition_id=self.fair)
        incident_id = self.report(condition_id=self.fair)
        self.invoke(
            conditions.update_condition,
            condition_id=self.fair,
            revision=1,
            values={"name": "Worn", "sort_order": "20"},
        )
        changed = PropertyAssetEvent.objects.get(
            asset_id=self.asset_id, event_type="CONDITION_CHANGED"
        ).recorded_at
        renamed = PropertyConditionEvent.objects.get(condition_id=self.fair).recorded_at
        self.assertEqual(
            conditions.names_at(self.org.pk, [(self.fair, changed), (self.fair, renamed)]),
            {(self.fair, changed): "Fair", (self.fair, renamed): "Worn"},
        )
        path = f"/inventory/property/{self.asset_id}/"
        asset_page = self.call(property_detail, self.admin, path, asset_id=self.asset_id)
        self.assertContains(asset_page, "<dt>Condition</dt><dd>Worn</dd>")
        self.assertContains(asset_page, "Fair")
        path = f"/inventory/incidents/{incident_id}/"
        incident_page = self.call(incident_detail, self.admin, path, incident_id=incident_id)
        self.assertContains(incident_page, "<dt>Condition seen</dt><dd>Fair</dd>")
        self.assertNotContains(incident_page, "Worn")


class QuantityIncidentTests(QuantityCase):
    """A loss or damage of a returnable quantity is recorded only (OQ-110): nothing is released,
    posted or returned by the incident."""

    def report_on(self, assignment_id, actor=None, kind="LOSS"):
        return self.invoke(
            incidents.report_incident,
            actor,
            kind=kind,
            description="Synthetic batteries missing",
            assignment_id=assignment_id,
        ).body["incident_id"]

    def fixed(self, assignment_id):
        return (
            self.balance(self.shelf),
            LedgerTransaction.objects.count(),
            PropertyAssignmentEvent.objects.filter(assignment_id=assignment_id).count(),
            self.latest(assignment_id),
        )

    def test_the_holder_reports_on_their_own_quantity_and_it_is_recorded_only(self):
        mine = self.invoke(
            recipients.create_recipient,
            values={"name": "Synthetic crew member", "kind": "PERSON", "external": False},
            user_id=str(self.crew.pk),
        ).body["recipient_id"]
        assignment_id = self.assign_quantity(5, assignee_id=mine)["assignment_id"]
        self.assertEqual(self.latest(assignment_id), ("ASSIGNED", "INDEFINITE", 5, 0))
        # A malfunction is an asset's (OQ-110); someone else's quantity is not theirs to report.
        with self.assertRaises(CommandRefused) as raised:
            self.report_on(assignment_id, self.crew, kind="MALFUNCTION")
        self.assertEqual(raised.exception.reason_code, "INVALID_KIND")
        other = self.assign_quantity(2)["assignment_id"]
        with self.assertRaises(CommandDenied):
            self.report_on(other, self.crew)
        # Taken after the second assignment, which moves the shelf and the ledger itself.
        before = self.fixed(assignment_id)
        for kind in ("LOSS", "DAMAGE"):
            with self.subTest(kind=kind):
                incident_id = self.report_on(assignment_id, self.crew, kind=kind)
                row = PropertyIncident.objects.get(pk=incident_id)
                self.assertEqual((row.asset_id, str(row.assignment_id)), (None, assignment_id))
                self.assertEqual(incidents.outcomes_for(row), ("RECORDED",))
                for outcome in ("AVAILABLE", "UNAVAILABLE", "RETIRED", "WRITTEN_OFF"):
                    with self.assertRaises(CommandRefused) as raised:
                        self.invoke(
                            incidents.resolve_incident,
                            incident_id=incident_id,
                            revision=1,
                            outcome=outcome,
                            reason="Synthetic",
                        )
                    self.assertEqual(raised.exception.reason_code, "OUTCOME_NOT_ALLOWED")
                with self.assertRaises(CommandDenied):
                    self.invoke(
                        incidents.resolve_incident,
                        self.crew,
                        incident_id=incident_id,
                        revision=1,
                        outcome="RECORDED",
                        reason="Synthetic",
                    )
                self.invoke(
                    incidents.resolve_incident,
                    incident_id=incident_id,
                    revision=1,
                    outcome="RECORDED",
                    reason="Synthetic noted",
                )
                row.refresh_from_db()
                self.assertEqual((row.status, row.outcome), ("RESOLVED", "RECORDED"))
                # The quantity, the ledger and the assignment are as they were, still open.
                self.assertEqual(self.fixed(assignment_id), before)
                assignment = PropertyAssignment.objects.get(pk=assignment_id)
                self.assertFalse(assignments.is_closed(assignments.latest_event(assignment)))
