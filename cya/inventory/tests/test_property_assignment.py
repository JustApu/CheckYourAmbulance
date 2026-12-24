"""Property assignment and default return policies (SPEC 10.13 PROP-5, PROP-6, IAZ-2, IAZ-5;
issue #613 part A: individually tracked assets)."""

import datetime
import importlib
from concurrent.futures import ThreadPoolExecutor
from unittest import mock
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.db.models import F
from django.http import Http404
from django.test import RequestFactory

from cya.accounts.fields import new_id
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.core.audit_repository import append_receipt
from cya.core.models import AuditEvent
from cya.inventory import assignment as assignments
from cya.inventory import catalog, recipients
from cya.inventory import property as assets
from cya.inventory.assignment_views import assignment_detail, my_property, return_policies
from cya.inventory.home_views import home as inventory_home
from cya.inventory.models import (
    PropertyAsset,
    PropertyAssetEvent,
    PropertyAssignment,
    PropertyAssignmentEvent,
    PropertyReturnPolicy,
)
from cya.inventory.property_views import property_detail
from cya.inventory.tests.test_catalog import GLOVES
from cya.inventory.tests.test_property import ASSET, MONITOR, PropertyCase
from cya.routing.modules import INVENTORY, VEHICLE_CHECKS, test_agency_modules
from cya.testing.assignments import record_assignment


class AssignmentCase(PropertyCase):
    def setUp(self):
        super().setUp()
        self.asset_id = self.add()

    def assign(self, asset_id=None, actor=None, **kwargs):
        kwargs.setdefault("assignee_kind", "RECIPIENT")
        if kwargs["assignee_kind"] == "RECIPIENT":
            kwargs.setdefault("assignee_id", self.person)
        return self.change(assignments.assign, asset_id or self.asset_id, actor, **kwargs).body[
            "assignment_id"
        ]

    def assign_refused(self, asset_id=None, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.assign(asset_id, actor, **kwargs)
        return raised.exception.reason_code

    def revision(self, assignment_id):
        return PropertyAssignmentEvent.objects.filter(assignment_id=assignment_id).count()

    def act(self, command, assignment_id, actor=None, **kwargs):
        kwargs.setdefault("revision", self.revision(assignment_id))
        return self.invoke(command, actor, assignment_id=assignment_id, **kwargs)

    def act_refused(self, command, assignment_id, actor=None, **kwargs):
        with self.assertRaises(CommandRefused) as raised:
            self.act(command, assignment_id, actor, **kwargs)
        return raised.exception.reason_code

    def history(self, assignment_id):
        return list(
            PropertyAssignmentEvent.objects.filter(assignment_id=assignment_id)
            .order_by("sequence")
            .values_list("event_type", flat=True)
        )

    def policy(self, scope, policy, days=None, actor=None, **key):
        current = assignments._latest_policy(
            str(self.org.pk),
            **({"item_id": key["item_id"]} if scope == "ITEM" else {"category": key["category"]}),
        )
        return self.invoke(
            assignments.set_default_policy,
            actor,
            scope=scope,
            policy=policy,
            days=days,
            revision=current.revision if current else 0,
            **key,
        ).body["policy_id"]

    def today(self):
        return datetime.date.today()

    def fixed(self, asset_id=None):
        """What an assignment never changes: where the asset is and who is accountable."""
        row = self.row(asset_id or self.asset_id)
        return (row.location_id, row.responsible_id, row.home_location_id)


class AssignmentCommandTests(AssignmentCase):
    def test_each_assignee_kind_is_assigned_and_returned(self):
        other = self.add(values={"asset_tag": "B-1"})
        cases = {
            "RECIPIENT": {"assignee_id": self.person},
            "VEHICLE": {"vehicle_text": "Synthetic Medic 7"},
            "LOCATION": {"assignee_id": self.other_station},
            "ASSET": {"assignee_id": other},
        }
        for kind, assignee in cases.items():
            with self.subTest(kind=kind), test_agency_modules({INVENTORY}, agency_id=self.org.pk):
                assignment_id = self.assign(assignee_kind=kind, kind="INDEFINITE", **assignee)
                row = PropertyAssignment.objects.get(pk=assignment_id)
                self.assertEqual((row.assignee_kind, row.kind), (kind, "INDEFINITE"))
                self.assertEqual(self.history(assignment_id), ["ASSIGNED"])
                audit = AuditEvent.objects.get(
                    action="PROPERTY_ASSIGNMENT_ASSIGN", target_id=assignment_id
                )
                self.assertEqual(
                    (audit.target_type, audit.outcome), ("PROPERTY_ASSIGNMENT", "SUCCEEDED")
                )
                custodian = self.row(self.asset_id).custodian_id
                self.assertEqual(
                    str(custodian) if custodian else None,
                    self.person if kind == "RECIPIENT" else None,
                )
                self.act(assignments.return_assignment, assignment_id)
                self.assertEqual(self.history(assignment_id), ["ASSIGNED", "RETURNED"])
                self.assertIsNone(self.row(self.asset_id).custodian_id)

    def test_with_vehicle_checks_the_vehicle_is_one_of_the_agencys(self):
        vehicle = self.vehicles[0]
        with test_agency_modules({INVENTORY, VEHICLE_CHECKS}, agency_id=self.org.pk):
            self.assertEqual(
                self.assign_refused(
                    assignee_kind="VEHICLE", vehicle_text="Medic 7", kind="INDEFINITE"
                ),
                "ASSIGNEE_INVALID",
            )
            self.assertEqual(
                self.assign_refused(assignee_kind="VEHICLE", kind="INDEFINITE"),
                "VEHICLE_REQUIRED",
            )
            assignment_id = self.assign(
                assignee_kind="VEHICLE", assignee_id=str(vehicle.pk), kind="INDEFINITE"
            )
        self.assertEqual(PropertyAssignment.objects.get(pk=assignment_id).vehicle_id, vehicle.pk)
        # Without vehicle checks the ambulance is named in text.
        self.act(assignments.return_assignment, assignment_id)
        with test_agency_modules({INVENTORY}, agency_id=self.org.pk):
            self.assertEqual(
                self.assign_refused(
                    assignee_kind="VEHICLE", assignee_id=str(vehicle.pk), kind="INDEFINITE"
                ),
                "VEHICLE_NOT_OFFERED",
            )
            self.assertEqual(
                self.assign_refused(assignee_kind="VEHICLE", kind="INDEFINITE"),
                "AMBULANCE_NAME_REQUIRED",
            )

    def test_refusals_name_their_reason(self):
        future = (self.today() + datetime.timedelta(days=7)).isoformat()
        past = (self.today() - datetime.timedelta(days=2)).isoformat()
        cases = {
            "ASSIGNEE_INVALID": {"assignee_kind": "NOBODY"},
            "ASSIGNEE_REQUIRED": {"assignee_kind": "LOCATION", "kind": "INDEFINITE"},
            "RECIPIENT_NOT_FOUND": {"assignee_id": str(uuid4()), "kind": "INDEFINITE"},
            "LOCATION_INVALID": {
                "assignee_kind": "LOCATION",
                "assignee_id": str(uuid4()),
                "kind": "INDEFINITE",
            },
            "ASSIGNEE_ASSET_NOT_FOUND": {
                "assignee_kind": "ASSET",
                "assignee_id": str(uuid4()),
                "kind": "INDEFINITE",
            },
            "INVALID_KIND": {"kind": "FOREVER"},
            "KIND_REQUIRED": {},
            "EXPECTED_RETURN_REQUIRED": {"kind": "TEMPORARY"},
            "EXPECTED_RETURN_NOT_ALLOWED": {"kind": "INDEFINITE", "expected_return_on": future},
            "INVALID_EXPECTED_RETURN": {"kind": "TEMPORARY", "expected_return_on": "2026-02-30"},
            "EXPECTED_RETURN_IN_PAST": {"kind": "TEMPORARY", "expected_return_on": past},
            "PERMANENT_NEEDS_RECIPIENT": {
                "assignee_kind": "LOCATION",
                "assignee_id": self.other_station,
                "kind": "PERMANENT",
            },
            "STALE_REVISION": {"kind": "INDEFINITE", "revision": 99},
        }
        for code, kwargs in cases.items():
            with self.subTest(code=code):
                self.assertEqual(self.assign_refused(**kwargs), code)
        self.assertEqual(
            self.assign_refused(
                assignee_kind="ASSET", assignee_id=self.asset_id, kind="INDEFINITE"
            ),
            "ASSIGNEE_INVALID",
        )
        self.assertFalse(PropertyAssignment.objects.exists())

        assignment_id = self.assign(kind="INDEFINITE")
        self.assertEqual(self.assign_refused(kind="INDEFINITE"), "ASSET_ALREADY_ASSIGNED")
        self.assertEqual(
            self.act_refused(assignments.return_assignment, assignment_id, revision=5),
            "STALE_REVISION",
        )
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(
            self.act_refused(assignments.return_assignment, assignment_id), "ASSIGNMENT_RETURNED"
        )
        self.assertEqual(
            self.act_refused(
                assignments.convert_assignment,
                str(uuid4()),
                revision=1,
                kind="PERMANENT",
                reason="x",
            ),
            "ASSIGNMENT_NOT_FOUND",
        )

    def test_a_denied_assignment_is_audited_and_changes_nothing(self):
        self.allow("property", self.other_station)
        with self.assertRaises(CommandDenied):
            self.assign(actor=self.supervisor, kind="INDEFINITE")
        self.assertFalse(PropertyAssignment.objects.exists())
        self.assertTrue(
            AuditEvent.objects.filter(
                action="PROPERTY_ASSIGNMENT_ASSIGN", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        # Assigning to another asset also needs property at that asset's home.
        there = self.add(home=self.location("Synthetic station 3"), values={"asset_tag": "T-1"})
        self.allow("property", self.station)
        with self.assertRaises(CommandDenied):
            self.assign(
                actor=self.supervisor, assignee_kind="ASSET", assignee_id=there, kind="INDEFINITE"
            )
        assignment_id = self.assign(kind="INDEFINITE")
        with self.assertRaises(CommandDenied):
            self.act(assignments.return_assignment, assignment_id, actor=self.crew)
        self.assertEqual(self.history(assignment_id), ["ASSIGNED"])

    def test_a_replayed_assignment_changes_nothing_more(self):
        context = self.context(self.admin)
        kwargs = {
            "asset_id": self.asset_id,
            "revision": 1,
            "assignee_kind": "RECIPIENT",
            "assignee_id": self.person,
            "kind": "INDEFINITE",
        }
        with test_agency_modules({INVENTORY}):
            first = assignments.assign(**kwargs, **context)
            again = assignments.assign(**kwargs, **context)
        self.assertTrue(again.replayed)
        self.assertEqual(again.body["assignment_id"], first.body["assignment_id"])
        self.assertEqual(PropertyAssignment.objects.count(), 1)
        self.assertEqual(PropertyAssignmentEvent.objects.count(), 1)

    def to_asset(self, subject, target):
        return self.assign(subject, assignee_kind="ASSET", assignee_id=target, kind="INDEFINITE")

    def cycle_refused(self, subject, target):
        before = (PropertyAssignment.objects.count(), PropertyAssignmentEvent.objects.count())
        revision = self.row(subject).revision
        self.assertEqual(
            self.assign_refused(
                subject, assignee_kind="ASSET", assignee_id=target, kind="INDEFINITE"
            ),
            "ASSIGNMENT_CYCLE",
        )
        after = (PropertyAssignment.objects.count(), PropertyAssignmentEvent.objects.count())
        self.assertEqual(after, before, "nothing written")
        self.assertEqual(self.row(subject).revision, revision)

    def test_an_assignment_chain_never_makes_an_asset_part_of_itself(self):
        a = self.asset_id
        b = self.add(values={"asset_tag": "B-1"})
        c = self.add(values={"asset_tag": "C-1"})
        # Direct: refused as an invalid assignee (see test_refusals_name_their_reason).
        self.assertEqual(
            self.assign_refused(a, assignee_kind="ASSET", assignee_id=a, kind="INDEFINITE"),
            "ASSIGNEE_INVALID",
        )
        # Two hops: A to B, then B to A.
        a_to_b = self.to_asset(a, b)
        self.cycle_refused(b, a)
        # Three hops: A to B, B to C, then C to A.
        b_to_c = self.to_asset(b, c)
        self.cycle_refused(c, a)
        # Once B's assignment is returned, C to A no longer closes a chain.
        self.act(assignments.return_assignment, b_to_c)
        self.to_asset(c, a)
        self.assertEqual(self.history(a_to_b), ["ASSIGNED"])

    def test_an_attachment_counts_as_part_of_the_chain(self):
        b = self.add(values={"asset_tag": "B-1"})
        c = self.add(values={"asset_tag": "C-1"})
        # A is attached to B (PROP-3), and B is assigned to C: C cannot be assigned to A.
        self.change(assets.attach_asset, self.asset_id, parent_id=b)
        self.to_asset(b, c)
        self.cycle_refused(c, self.asset_id)

    def test_attaching_never_closes_a_chain_through_an_assignment(self):
        b = self.add(values={"asset_tag": "B-1"})
        # A is assigned to B: B cannot be attached to A (PROP-3, the attach path).
        self.to_asset(self.asset_id, b)
        revision = self.row(b).revision
        events = PropertyAssetEvent.objects.count()
        self.assertEqual(
            self.refused(assets.attach_asset, b, parent_id=self.asset_id), "ASSET_CYCLE"
        )
        self.assertIsNone(self.row(b).parent_id)
        self.assertEqual(self.row(b).revision, revision)
        self.assertEqual(PropertyAssetEvent.objects.count(), events, "nothing written")
        # The database refuses a raw update that would close the same mixed chain.
        with self.assertRaisesRegex(DatabaseError, "contain itself"):
            with transaction.atomic():
                PropertyAsset.objects.filter(pk=b).update(
                    parent_id=self.asset_id, revision=F("revision") + 1
                )
        self.assertIsNone(self.row(b).parent_id)

    def test_concurrent_assignments_of_one_asset_have_one_winner(self):
        self.allow("property", self.station)

        def assign(actor):
            try:
                return self.assign(actor=actor, kind="INDEFINITE", revision=1)
            except CommandRefused as error:
                return error
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(assign, (self.admin, self.supervisor)))
        self.assertEqual(sum(isinstance(result, CommandRefused) for result in results), 1)
        self.assertEqual(PropertyAssignment.objects.count(), 1)
        self.assertEqual(PropertyAssignmentEvent.objects.count(), 1)


class PermanentIssueTests(AssignmentCase):
    def test_a_permanent_issue_restores_the_previous_status_when_returned(self):
        self.change(assets.set_status, self.asset_id, status="OUT_OF_SERVICE")
        self.change(assets.move_asset, self.asset_id, location_id=self.other_station)
        self.change(assets.set_responsible, self.asset_id, recipient_id=self.unit)
        before = self.fixed()
        assignment_id = self.assign(kind="PERMANENT")
        row = self.row(self.asset_id)
        self.assertEqual((row.status, str(row.custodian_id)), ("PERMANENTLY_ISSUED", self.person))
        self.assertEqual(
            PropertyAssignment.objects.get(pk=assignment_id).prior_status, "OUT_OF_SERVICE"
        )
        self.assertEqual(self.fixed(), before)
        self.assertEqual(self.events(self.asset_id)[-2:], ["CUSTODY_CHANGED", "STATUS_CHANGED"])
        # One command wrote both asset events and the assignment's (PROP-2, PROP-6).
        commands = set(
            PropertyAssetEvent.objects.filter(asset_id=self.asset_id)
            .order_by("-sequence")
            .values_list("command_id", flat=True)[:2]
        )
        self.assertEqual(len(commands), 1)

        self.act(assignments.return_assignment, assignment_id)
        row = self.row(self.asset_id)
        self.assertEqual((row.status, row.custodian_id), ("OUT_OF_SERVICE", None))
        self.assertEqual(self.fixed(), before)

    def test_converting_back_restores_the_previous_status_and_keeps_the_assignment(self):
        self.change(assets.set_status, self.asset_id, status="OUT_OF_SERVICE")
        before = self.fixed()
        assignment_id = self.assign(kind="INDEFINITE")
        self.assertEqual(
            self.act_refused(
                assignments.convert_assignment, assignment_id, kind="PERMANENT", reason=""
            ),
            "REASON_REQUIRED",
        )
        self.act(
            assignments.convert_assignment, assignment_id, kind="PERMANENT", reason="Synthetic gift"
        )
        self.assertEqual(self.row(self.asset_id).status, "PERMANENTLY_ISSUED")
        converted = PropertyAssignmentEvent.objects.get(
            assignment_id=assignment_id, event_type="CONVERTED"
        )
        self.assertEqual(
            (converted.kind, converted.prior_status, converted.reason),
            ("PERMANENT", "OUT_OF_SERVICE", "Synthetic gift"),
        )
        self.act(
            assignments.convert_assignment,
            assignment_id,
            kind="INDEFINITE",
            reason="Synthetic change of plan",
        )
        row = self.row(self.asset_id)
        self.assertEqual((row.status, str(row.custodian_id)), ("OUT_OF_SERVICE", self.person))
        self.assertEqual(self.fixed(), before)
        self.assertEqual(self.history(assignment_id), ["ASSIGNED", "CONVERTED", "CONVERTED"])
        self.assertEqual(
            self.act_refused(
                assignments.convert_assignment, assignment_id, kind="TEMPORARY", reason="x"
            ),
            "NOT_A_CONVERSION",
        )

    def test_a_conversion_to_permanent_needs_the_assignee_as_custodian(self):
        assignment_id = self.assign(kind="INDEFINITE")
        self.change(assets.set_custodian, self.asset_id, recipient_id=self.unit)
        self.assertEqual(
            self.act_refused(
                assignments.convert_assignment, assignment_id, kind="PERMANENT", reason="x"
            ),
            "CUSTODIAN_NOT_ASSIGNEE",
        )
        # The return leaves a custodian who is not the assignee in place.
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(str(self.row(self.asset_id).custodian_id), self.unit)

    def test_the_status_command_no_longer_issues_permanently(self):
        self.assertEqual(
            self.refused(
                assets.set_status, self.asset_id, status="PERMANENTLY_ISSUED", reason="Synthetic"
            ),
            "PERMANENT_ISSUE_VIA_ASSIGNMENT",
        )
        self.assign(kind="PERMANENT")
        self.assertEqual(
            self.refused(assets.set_status, self.asset_id, status="IN_SERVICE", reason="x"),
            "PERMANENT_ISSUE_VIA_ASSIGNMENT",
        )
        self.assertEqual(self.assign_refused(kind="INDEFINITE"), "ASSET_ALREADY_ASSIGNED")

    def test_a_custody_change_never_moves_or_reassigns_responsibility(self):
        self.change(assets.move_asset, self.asset_id, location_id=self.other_station)
        self.change(assets.set_responsible, self.asset_id, recipient_id=self.unit)
        before = self.fixed()
        assignment_id = self.assign(kind="INDEFINITE")
        self.act(
            assignments.override_policy,
            assignment_id,
            kind="TEMPORARY",
            expected_return_on=(self.today() + datetime.timedelta(days=3)).isoformat(),
            reason="Synthetic loan",
        )
        self.change(assets.set_custodian, self.asset_id, recipient_id=self.unit)
        self.act(assignments.return_assignment, assignment_id)
        self.assertEqual(self.fixed(), before)


CATEGORIZED = {**MONITOR, "internal_id": "MON-2", "category": "Monitors"}


class ReturnPolicyTests(AssignmentCase):
    def setUp(self):
        super().setUp()
        self.item_id = self.create_item(**CATEGORIZED)
        self.asset_id = self.add(item_id=self.item_id, values={"asset_tag": "CAT-1"})

    def test_an_item_policy_wins_over_its_category(self):
        self.policy("CATEGORY", "DAYS", days=14, category="Monitors")
        self.policy("ITEM", "INDEFINITE", item_id=self.item_id)
        assignment_id = self.assign()
        row = PropertyAssignment.objects.get(pk=assignment_id)
        self.assertEqual(
            (row.kind, row.return_policy, row.policy_overridden),
            ("INDEFINITE", "INDEFINITE", False),
        )
        self.act(assignments.return_assignment, assignment_id)
        # Removing the item's own default falls back to the category's (DAYS sets the date).
        self.policy("ITEM", "NONE", item_id=self.item_id)
        assignment_id = self.assign()
        row = PropertyAssignment.objects.get(pk=assignment_id)
        self.assertEqual((row.kind, row.return_policy_days), ("TEMPORARY", 14))
        self.assertEqual(row.expected_return_on - datetime.timedelta(days=14), self.today())

    def test_a_category_matches_on_its_exact_text(self):
        self.policy("CATEGORY", "NEVER_RETURNED", category="monitors")
        self.assertIsNone(assignments.policy_for(str(self.org.pk), self.row(self.asset_id).item))
        self.policy("CATEGORY", "NEVER_RETURNED", category="Monitors")
        assignment_id = self.assign()
        self.assertEqual(PropertyAssignment.objects.get(pk=assignment_id).kind, "PERMANENT")
        self.assertEqual(self.row(self.asset_id).status, "PERMANENTLY_ISSUED")
        self.act(assignments.return_assignment, assignment_id)
        # Renaming the category leaves its policy behind.
        self.invoke(
            catalog.update_item,
            item_id=self.item_id,
            revision=1,
            values={**GLOVES, **CATEGORIZED, "category": "Cardiac monitors"},
        )
        self.assertIsNone(assignments.policy_for(str(self.org.pk), self.row(self.asset_id).item))

    def test_other_terms_than_the_policy_need_a_reason(self):
        self.policy("ITEM", "DAYS", days=7, item_id=self.item_id)
        self.assertEqual(self.assign_refused(kind="INDEFINITE"), "OVERRIDE_REASON_REQUIRED")
        later = (self.today() + datetime.timedelta(days=30)).isoformat()
        self.assertEqual(
            self.assign_refused(kind="TEMPORARY", expected_return_on=later),
            "OVERRIDE_REASON_REQUIRED",
        )
        assignment_id = self.assign(
            kind="TEMPORARY", expected_return_on=later, override_reason="Synthetic long course"
        )
        row = PropertyAssignment.objects.get(pk=assignment_id)
        self.assertTrue(row.policy_overridden)
        self.assertEqual(row.override_reason, "Synthetic long course")
        self.assertEqual(
            self.act_refused(
                assignments.override_policy, assignment_id, kind="INDEFINITE", reason=""
            ),
            "OVERRIDE_REASON_REQUIRED",
        )
        self.act(assignments.override_policy, assignment_id, kind="INDEFINITE", reason="Synthetic")
        self.assertEqual(self.history(assignment_id), ["ASSIGNED", "POLICY_OVERRIDDEN"])

    def test_policies_need_catalog_at_the_root_and_valid_values(self):
        # catalog can only be granted at the root (ROOT_PERMISSION_REQUIRED), so a supervisor
        # with property at a station stands for one without catalog there.
        self.allow("property", self.station)
        with self.assertRaises(CommandDenied):
            self.policy("CATEGORY", "INDEFINITE", actor=self.supervisor, category="Monitors")
        self.assertTrue(
            AuditEvent.objects.filter(
                action="PROPERTY_RETURN_POLICY_SET", outcome="DENIED", actor_user=self.supervisor
            ).exists()
        )
        consumable = self.create_item(**{**GLOVES, "internal_id": "GLV-9"})
        cases = {
            "INVALID_RETURN_POLICY": {"scope": "ITEM", "policy": "SOMETIMES"},
            "INVALID_RETURN_DAYS": {"scope": "ITEM", "policy": "DAYS", "days": 0},
            "ITEM_NOT_ASSIGNABLE": {"scope": "ITEM", "policy": "INDEFINITE", "item": consumable},
            "INVALID_CATEGORY": {"scope": "CATEGORY", "policy": "INDEFINITE", "category": " x"},
            "NO_CHANGE": {"scope": "ITEM", "policy": "NONE"},
        }
        for code, case in cases.items():
            with self.subTest(code=code):
                scope = case["scope"]
                key = (
                    {"item_id": case.get("item", self.item_id)}
                    if scope == "ITEM"
                    else {"category": case["category"]}
                )
                self.assertEqual(
                    self.refusal(
                        assignments.set_default_policy,
                        scope=scope,
                        policy=case["policy"],
                        days=case.get("days"),
                        revision=0,
                        **key,
                    ),
                    code,
                )
        self.assertFalse(PropertyReturnPolicy.objects.exists())
        policy_id = self.policy("ITEM", "DAYS", days=10, item_id=self.item_id)
        audit = AuditEvent.objects.get(action="PROPERTY_RETURN_POLICY_SET", outcome="SUCCEEDED")
        self.assertEqual(
            (audit.target_type, str(audit.target_id)), ("PROPERTY_RETURN_POLICY", policy_id)
        )
        self.assertEqual(
            self.refusal(
                assignments.set_default_policy,
                scope="ITEM",
                policy="INDEFINITE",
                revision=0,
                item_id=self.item_id,
            ),
            "STALE_REVISION",
        )


class AssignmentDatabaseTests(AssignmentCase):
    def receipt(self, command_type, **response):
        with transaction.atomic():
            return append_receipt(
                organization=self.org,
                operation_id=new_id(),
                actor_user=self.admin,
                command_type=command_type,
                request_digest="0" * 64,
                response_status=200,
                response_body=response,
                correlation_id=new_id(),
            )

    def test_assignment_rows_and_history_are_append_only(self):
        assignment_id = self.assign(kind="INDEFINITE")
        with self.assertRaisesRegex(DatabaseError, "append-only"):
            PropertyAssignment.objects.filter(pk=assignment_id).update(kind="PERMANENT")
        with self.assertRaisesRegex(DatabaseError, "append-only"):
            PropertyAssignmentEvent.objects.filter(assignment_id=assignment_id).delete()
        policy_id = self.policy("ITEM", "INDEFINITE", item_id=self.item_id)
        with self.assertRaisesRegex(DatabaseError, "append-only"):
            PropertyReturnPolicy.objects.filter(pk=policy_id).update(days=3)

    def test_a_raw_insert_outside_a_command_is_refused(self):
        with self.assertRaisesRegex(DatabaseError, "written by its command"):
            PropertyAssignment.objects.create(
                organization=self.org,
                asset_id=self.asset_id,
                home_location_id=self.station,
                assignee_kind="LOCATION",
                location_id=self.other_station,
                kind="INDEFINITE",
            )
        receipt = self.receipt(assignments.POLICY_SET, policy_id=str(uuid4()))
        with self.assertRaisesRegex(DatabaseError, "attribution mismatch"):
            PropertyReturnPolicy.objects.create(
                organization=self.org,
                scope="ITEM",
                item_id=self.item_id,
                revision=1,
                policy="INDEFINITE",
                command=receipt,
                actor_user=self.admin,
                recorded_at=receipt.recorded_at,
            )
        self.assertFalse(PropertyAssignment.objects.exists())

    def test_the_database_refuses_a_second_open_assignment(self):
        location = self.row(self.asset_id).home_location
        with transaction.atomic():
            record_assignment(
                organization=self.org,
                user=self.admin,
                asset=self.row(self.asset_id),
                location=location,
            )
        with self.assertRaisesRegex(DatabaseError, "already has an open assignment"):
            record_assignment(
                organization=self.org,
                user=self.admin,
                asset=self.row(self.asset_id),
                location=location,
            )
        self.assertEqual(PropertyAssignment.objects.count(), 1)

    def test_the_database_refuses_a_command_bound_insert_that_closes_a_cycle(self):
        b = self.add(values={"asset_tag": "B-1"})
        self.assign(assignee_kind="ASSET", assignee_id=b, kind="INDEFINITE")
        assignment_id = new_id()
        receipt = self.receipt(assignments.ASSIGN, assignment_id=assignment_id, asset_id=b)
        with self.assertRaisesRegex(DatabaseError, "part of itself"):
            with transaction.atomic():
                PropertyAssignment.objects.create(
                    id=assignment_id,
                    organization=self.org,
                    asset_id=b,
                    home_location_id=self.station,
                    assignee_kind="ASSET",
                    target_asset_id=self.asset_id,
                    kind="INDEFINITE",
                )
        self.assertFalse(PropertyAssignment.objects.filter(asset_id=b).exists())
        self.assertIsNotNone(receipt)

    def test_the_rules_migration_refuses_to_reverse_while_assignments_exist(self):
        rules = importlib.import_module("cya.inventory.migrations.0043_property_assignment_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_assignment_rows(live_apps, editor)
        self.assign(kind="INDEFINITE")
        with self.assertRaises(RuntimeError):
            rules.refuse_reverse_with_assignment_rows(live_apps, editor)

    def test_the_quantity_rules_migration_also_refuses_while_an_asset_assignment_exists(self):
        """0045 is the first migration a reverse to 0042 unapplies, and MariaDB keeps DDL that
        ran before a later guard refuses: its guard refuses asset-only assignments too (host M691,
        2026-12-17)."""
        rules = importlib.import_module("cya.inventory.migrations.0045_property_quantity_rules")
        from django.apps import apps as live_apps

        editor = mock.Mock(connection=connection)
        rules.refuse_reverse_with_quantity_rows(live_apps, editor)
        self.assign(kind="INDEFINITE")
        with self.assertRaisesRegex(RuntimeError, "property_assignment holds rows"):
            rules.refuse_reverse_with_quantity_rows(live_apps, editor)


class AssignmentPageTests(AssignmentCase):
    def call(self, view, user, path, method="get", data=None, **kwargs):
        factory = RequestFactory()
        if method == "post":
            request = factory.post(path, {"operation_id": str(uuid4()), **(data or {})})
        else:
            request = factory.get(path, data or {})
        request.cya_user = user
        with test_agency_modules({INVENTORY}):
            return view(request, **kwargs)

    def test_the_asset_page_assigns_and_the_assignment_page_returns(self):
        path = f"/inventory/property/{self.asset_id}/"
        page = self.call(property_detail, self.admin, path, asset_id=self.asset_id)
        self.assertContains(page, 'name="assignee_kind"')
        self.assertContains(page, '<label for="assign-kind">Kind</label>', html=False)
        response = self.call(
            property_detail,
            self.admin,
            path,
            method="post",
            data={
                "action": "assign",
                "revision": "1",
                "assignee_kind": "LOCATION",
                "location_id": self.other_station,
                "kind": "INDEFINITE",
            },
            asset_id=self.asset_id,
        )
        self.assertEqual(response.status_code, 302)
        assignment = PropertyAssignment.objects.get()
        detail_path = f"/inventory/assignments/{assignment.pk}/"
        detail = self.call(
            assignment_detail, self.admin, detail_path, assignment_id=str(assignment.pk)
        )
        self.assertContains(detail, "Synthetic station 2")
        self.assertContains(detail, 'name="operation_id"')
        response = self.call(
            assignment_detail,
            self.admin,
            detail_path,
            method="post",
            data={"action": "return", "assignment_revision": "1"},
            assignment_id=str(assignment.pk),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.history(assignment.pk), ["ASSIGNED", "RETURNED"])

    def test_assignment_page_gets_vehicle_label_through_the_facade(self):
        vehicle = self.vehicles[0]
        with test_agency_modules({INVENTORY, VEHICLE_CHECKS}, agency_id=self.org.pk):
            assignment_id = self.assign(
                assignee_kind="VEHICLE", assignee_id=str(vehicle.pk), kind="INDEFINITE"
            )
        detail = self.call(
            assignment_detail,
            self.admin,
            f"/inventory/assignments/{assignment_id}/",
            assignment_id=assignment_id,
        )
        self.assertContains(detail, vehicle.display_name)
        page = self.call(
            property_detail,
            self.admin,
            f"/inventory/property/{self.asset_id}/",
            asset_id=self.asset_id,
        )
        self.assertContains(page, vehicle.display_name)

    def test_an_assignment_at_another_home_reads_as_not_found(self):
        assignment_id = self.assign(kind="INDEFINITE")
        self.allow("property", self.other_station)
        with self.assertRaises(Http404):
            self.call(
                assignment_detail,
                self.supervisor,
                f"/inventory/assignments/{assignment_id}/",
                assignment_id=assignment_id,
            )

    def test_my_property_shows_only_my_own(self):
        mine = self.invoke(
            recipients.create_recipient,
            values={"name": "Synthetic Crew Member", "kind": "PERSON", "external": False},
            user_id=str(self.crew.pk),
        ).body["recipient_id"]
        other = self.add(values={"asset_tag": "OTHER-1"})
        self.assign(assignee_id=mine, kind="INDEFINITE")
        self.assign(other, assignee_id=self.person, kind="INDEFINITE")
        page = self.call(my_property, self.crew, "/inventory/my-property/")
        self.assertContains(page, ASSET["asset_tag"])
        self.assertNotContains(page, "OTHER-1")
        nobody = self.call(my_property, self.supervisor, "/inventory/my-property/")
        self.assertNotContains(nobody, ASSET["asset_tag"])
        self.assertNotContains(nobody, "OTHER-1")

    def test_the_policy_editor_needs_catalog_at_the_root(self):
        self.assertEqual(
            self.call(return_policies, self.crew, "/inventory/return-policies/").status_code, 403
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                action="MANAGE_INVENTORY_RETURN_POLICIES", outcome="DENIED", actor_user=self.crew
            ).exists()
        )
        response = self.call(
            return_policies,
            self.admin,
            "/inventory/return-policies/",
            method="post",
            data={
                "scope": "ITEM",
                "item_id": self.item_id,
                "policy": "DAYS",
                "days": "5",
                "revision": "0",
            },
        )
        self.assertEqual(response.status_code, 302)
        page = self.call(return_policies, self.admin, "/inventory/return-policies/")
        self.assertContains(page, "Return within 5 days")
        self.assertContains(page, MONITOR["name"])
        home = RequestFactory().get("/inventory/")
        home.cya_user = self.admin
        with test_agency_modules({INVENTORY}):
            home_page = inventory_home(home)
        self.assertContains(home_page, "/inventory/return-policies/")
        self.assertContains(home_page, "/inventory/my-property/")
