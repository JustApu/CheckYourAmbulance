"""The database rules for a problem about an asset, written past the commands (issue #836).

Every attempt is rolled back, and the valid row is accepted first, so that each refusal is about
the one thing the test changed.
"""

# ruff: noqa: E402
from cya.testing.installed import require_module_for_tests

require_module_for_tests("equipment_maintenance")

import importlib
from datetime import timedelta
from unittest.mock import patch
from uuid import uuid4

from django.db import DatabaseError, connection, transaction
from django.utils import timezone

from cya.accounts.models import Organization
from cya.checklists.tests.support import ChecklistCase, InventoryAuditCleanup
from cya.core import admin_pages
from cya.core.audit_repository import append_receipt
from cya.deficiencies.acknowledgement import set_acknowledgement_maximum
from cya.deficiencies.categories import ensure_default_categories
from cya.deficiencies.models import (
    NO_INSTANCE,
    CheckSuspension,
    Deficiency,
    DeficiencyAffectedItem,
    DeficiencyCategory,
    DeficiencyEvent,
    DeficiencyScopeExpansion,
    DeficiencySeverity,
    VerificationScopeRow,
)
from cya.deficiencies.severity import ensure_default_severities
from cya.equipment_maintenance import checklist_commands
from cya.equipment_maintenance.models import EquipmentChecklistVersionItem
from cya.maintenance import assets
from cya.maintenance.bootstrap import bootstrap_maintenance_access
from cya.routing.modules import EQUIPMENT_MAINTENANCE, VEHICLE_CHECKS, test_agency_modules

RULES = importlib.import_module("cya.deficiencies.migrations.0005_asset_problem_rules")
LINKS = importlib.import_module("cya.module_links.migrations.0010_asset_problems")
MODULES = frozenset({EQUIPMENT_MAINTENANCE, VEHICLE_CHECKS})
NOBODY = ["EMT"]  # The role of a plain report; only the events of EMT_MAY accept it for a vehicle.
# For these a vehicle's rule accepts crew, so the actor without the right role is an officer whose
# category mark the problem does not have.
EMT_MAY = {
    "DEPENDENCY_ENTERED",
    "DEPENDENCY_REVISED",
    "DEPENDENCY_ENDED",
    "PROGRESS_NOTE",
    "EXTENSION_REQUESTED",
}


class Rollback(Exception):
    pass


class AssetProblemDatabaseCase(InventoryAuditCleanup, ChecklistCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("cya.maintenance.check_gate._OPEN", True))
        self.enterContext(test_agency_modules(MODULES, agency_id=str(self.org.pk)))
        self.enterContext(test_agency_modules(MODULES))
        bootstrap_maintenance_access(str(self.org.pk), EQUIPMENT_MAINTENANCE)
        started = timezone.now() - timedelta(days=1)
        ensure_default_severities(str(self.org.pk), started)
        ensure_default_categories(str(self.org.pk), started)
        self.monitor = self.asset("MON-1", "Power", "Leads")
        self.pump = self.asset("PUMP-1", "Battery")

    def asset(self, tag, *names):
        """An asset with a published checklist: (asset, its item pins in order)."""
        asset_id = assets.create_equipment_asset(
            values={"asset_tag": tag, "name": f"Synthetic {tag}"},
            **admin_pages.context_ids(self.admin),
        ).body["asset_id"]
        checklist_commands.save_checklist_draft(
            user=self.admin,
            asset_id=asset_id,
            checklist_id=None,
            source_version_id=None,
            expected_draft_id=None,
            expected_revision=0,
            items=[
                {
                    "name": name,
                    "instructions": "",
                    "kind": "condition",
                    "draft_item_id": str(uuid4()),
                }
                for name in names
            ],
            **admin_pages.context_ids(self.admin),
        )
        version = self.publish_asset(asset_id)
        rows = EquipmentChecklistVersionItem.objects.filter(version_id=version)
        return asset_id, [
            self.pin(asset_id, row.item_id, version) for row in rows.order_by("position")
        ]

    def edited(self, asset_id, pins):
        """The same items as a newer version of the checklist holds them."""
        old = EquipmentChecklistVersionItem.objects.filter(
            version_id=pins[0]["asset_item_version_id"]
        ).order_by("position")
        checklist_commands.save_checklist_draft(
            user=self.admin,
            asset_id=asset_id,
            checklist_id=str(old[0].checklist_id),
            source_version_id=str(old[0].version_id),
            expected_draft_id=None,
            expected_revision=0,
            items=[
                {
                    "name": f"{row.name} again",
                    "instructions": "",
                    "kind": "condition",
                    "item_id": str(row.item_id),
                }
                for row in old
            ],
            **admin_pages.context_ids(self.admin),
        )
        version = self.publish_asset(asset_id)
        return [{**row, "asset_item_version_id": version} for row in pins]

    def publish_asset(self, asset_id):
        draft = checklist_commands.EquipmentChecklistDraft.objects.get(asset_id=asset_id)
        return checklist_commands.publish_checklist_draft(
            user=self.admin,
            asset_id=asset_id,
            expected_draft_id=str(draft.pk),
            expected_revision=1,
            **admin_pages.context_ids(self.admin),
        ).body["version_id"]

    @staticmethod
    def pin(asset_id, item_id=None, version_id=None):
        return {
            "asset_id": asset_id,
            "asset_item_id": item_id,
            "asset_item_version_id": version_id,
        }

    def stamp(self, command_type, actor=None, roles=None):
        actor = actor or self.crew
        receipt = append_receipt(
            organization=self.org,
            operation_id=str(uuid4()),
            actor_user=actor,
            command_type=command_type,
            request_digest="0" * 64,
            response_status=201,
            response_body={"code": "SYNTHETIC"},
            correlation_id=str(uuid4()),
        )
        return {
            "organization_id": self.org.pk,
            "command": receipt,
            "recorded_at": receipt.recorded_at,
            "actor_user": actor,
            "actor_roles_at_time": roles or NOBODY,
        }

    def header(self, stamp, **subject):
        return Deficiency.all_subjects.create(
            operation_id=stamp["command"].operation_id,
            reported_at=stamp["recorded_at"],
            reporter=stamp["actor_user"],
            category_version=DeficiencyCategory.objects.filter(
                organization=self.org, vehicle_related=False, supply_related=False
            ).first(),
            severity_version=DeficiencySeverity.objects.filter(organization=self.org).first(),
            summary="Synthetic problem",
            description="Synthetic description.",
            **subject,
            **stamp,
        )

    def problem(self, affected=(), assignee=None, **subject):
        """A committed or rolled-back report, as the surrounding transaction decides."""
        with transaction.atomic():
            stamp = self.stamp("DEFICIENCY_REPORT")
            header = self.header(stamp, **subject)
            for row in affected:
                DeficiencyAffectedItem.objects.create(deficiency=header, **row, **stamp)
            self.event(header, stamp, "REPORTED", None, "OPEN", assignee=assignee)
        return header

    def event(self, header, stamp, event_type, before, after, **fields):
        last = DeficiencyEvent.objects.filter(deficiency=header).order_by("sequence").last()
        return DeficiencyEvent.objects.create(
            deficiency=header,
            sequence=last.sequence + 1 if last else 1,
            predecessor_event=last,
            event_type=event_type,
            from_status=before,
            to_status=after,
            **fields,
            **stamp,
        )

    def attempt(self, function):
        """None if the database takes everything `function` writes, else its refusal."""
        try:
            with transaction.atomic():
                function()
                raise Rollback
        except Rollback:
            return None
        except DatabaseError as error:
            return str(error)

    def takes(self, function):
        self.assertIsNone(self.attempt(function))

    def refuses(self, function, *expected):
        refusal = self.attempt(function)
        self.assertIsNotNone(refusal, "the database accepted an invalid row")
        for text in expected:
            self.assertIn(text, refusal)


class SubjectTests(AssetProblemDatabaseCase):
    def test_a_problem_names_exactly_one_subject_and_a_whole_item(self):
        asset_id, (power, _leads) = self.monitor
        vehicle = {"vehicle": self.vehicles[0]}
        for subject in (vehicle, {**vehicle, "item": self.masks}, self.pin(asset_id), power):
            self.takes(lambda subject=subject: self.problem(**subject))
        cases = {
            "no subject": {},
            "both": {**vehicle, "asset_id": asset_id},
            "asset with a vehicle's item": {"asset_id": asset_id, "item": self.masks},
            "asset with a compartment": {"asset_id": asset_id, "compartment": self.cabinet},
            "vehicle with an asset's item": {**power, "asset_id": None, **vehicle},
            "item without its asset": {**power, "asset_id": None},
            "item without its version": {**power, "asset_item_version_id": None},
            "version without its item": {**power, "asset_item_id": None},
        }
        for name, subject in cases.items():
            with self.subTest(name):
                self.refuses(
                    lambda subject=subject: self.problem(**subject), "deficiency_one_subject"
                )

    def test_a_pin_is_a_published_item_of_that_asset_and_agency(self):
        asset_id, (power, leads) = self.monitor
        pump_id, (battery,) = self.pump
        self.refuses(lambda: self.problem(**self.pin(str(uuid4()))), "deficiency_asset_org_fk")
        cases = {
            "another asset's item": {**battery, "asset_id": asset_id},
            "item of another version": {
                **power,
                "asset_item_version_id": battery["asset_item_version_id"],
            },
            "item that does not exist": {**power, "asset_item_id": str(uuid4())},
        }
        for name, subject in cases.items():
            with self.subTest(name):
                self.refuses(
                    lambda subject=subject: self.problem(**subject), "deficiency_asset_item_fk"
                )
        for row in (battery, {**battery, "asset_id": asset_id}):
            self.refuses(
                lambda row=row: self.problem([row], **self.pin(asset_id)), "foreign key constraint"
            )
        self.takes(lambda: self.problem([power, leads], **self.pin(asset_id)))
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        self.refuses(lambda: self.foreign_header(other, asset_id), "deficiency")

    def foreign_header(self, other, asset_id):
        stamp = {**self.stamp("DEFICIENCY_REPORT"), "organization_id": other.pk}
        self.header(stamp, **self.pin(asset_id))

    def test_an_item_row_is_of_the_kind_of_its_problem(self):
        asset_id, (power, _leads) = self.monitor
        definition = self.definition()
        masks = {"item": self.masks, "definition_id": definition}
        vehicle = {"vehicle": self.vehicles[0]}
        self.takes(lambda: self.problem([masks], **vehicle))
        self.refuses(
            lambda: self.problem([masks], **self.pin(asset_id)),
            "about the vehicle or the asset of its problem",
        )
        self.refuses(
            lambda: self.problem([power], **vehicle),
            "about the vehicle or the asset of its problem",
        )
        self.refuses(
            lambda: self.problem([{**power, "definition_id": definition}], **self.pin(asset_id)),
            "defaffect_subject",
        )
        self.refuses(
            lambda: self.problem([power, power], **self.pin(asset_id)), "defaffect_asset_item"
        )

    def definition(self):
        from cya.checklists.models import ChecklistItemDef

        self.published_version()
        return ChecklistItemDef.objects.filter(item=self.masks).first().pk

    def test_the_subject_never_changes(self):
        asset_id, (power, leads) = self.monitor
        header = self.problem(**power)
        rows = Deficiency.all_subjects.filter(pk=header.pk)
        for column, value in (
            ("asset_id", self.pump[0]),
            ("asset_item_id", leads["asset_item_id"]),
            ("asset_item_version_id", str(uuid4())),
        ):
            with self.subTest(column):
                self.refuses(
                    lambda column=column, value=value: rows.update(**{column: value}), "immutable"
                )
        self.assertFalse(Deficiency.objects.filter(pk=header.pk).exists())


class EventTests(AssetProblemDatabaseCase):
    def setUp(self):
        super().setUp()
        self.asset_problem = self.problem(**self.monitor[1][0])
        self.vehicle_problem = self.problem(vehicle=self.vehicles[0])

    def write(self, header, *steps, roles=None):
        """Write each step after the last: (command, event, status after, other fields).

        A number in a field that takes an instant is that many days after the command.
        """

        def insert():
            status, written = "OPEN", None
            for number, (command_type, event_type, after, fields) in enumerate(steps, 1):
                # Only the last step is under test; those before it are an administrator's.
                last = number == len(steps)
                stamp = self.stamp(command_type, roles=roles if last else ["ADMINISTRATOR"])
                values = {
                    name: stamp["recorded_at"] + timedelta(days=value)
                    if isinstance(value, int)
                    else value
                    for name, value in fields.items()
                }
                if event_type == "EXTENSION_DECIDED":
                    values["request_event"] = written
                written = self.event(header, stamp, event_type, status, after, **values)
                status = after

        return insert

    WHY = {"explanation": "Synthetic."}
    CORRECTED = (
        ("DEFICIENCY_START_WORK", "WORK_STARTED", "IN_PROGRESS", {}),
        ("DEFICIENCY_CORRECTION_RECORDED", "CORRECTION_RECORDED", "PENDING_VERIFICATION", {}),
    )
    ENTERED = (
        "DEFICIENCY_DEPENDENCY_ENTER",
        "DEPENDENCY_ENTERED",
        "AWAITING_EXTERNAL_DEPENDENCY",
        WHY,
    )
    REQUESTED = (
        ("DEFICIENCY_DEADLINE", "DEADLINE_SET", "OPEN", {"deadline": 5}),
        (
            "DEFICIENCY_EXTENSION_REQUEST",
            "EXTENSION_REQUESTED",
            "OPEN",
            {**WHY, "proposed_deadline": 9},
        ),
    )

    def test_the_groups_of_maintenance_decide_so_no_role_is_asked_for(self):
        """Every kind of event whose rule names roles, by an actor with none of them (MAZ-6)."""
        set_acknowledgement_maximum(maximum_days=30, **self.context())
        waiting = "AWAITING_EXTERNAL_DEPENDENCY"
        cases = [
            (("DEFICIENCY_ASSIGN", "ASSIGNED", "OPEN", {"assignee": self.crew}),),
            self.REQUESTED[:1],
            self.CORRECTED[:1],
            (self.ENTERED,),
            (
                self.ENTERED,
                ("DEFICIENCY_DEPENDENCY_REVISE", "DEPENDENCY_REVISED", waiting, self.WHY),
            ),
            (self.ENTERED, ("DEFICIENCY_DEPENDENCY_END", "DEPENDENCY_ENDED", "OPEN", {})),
            (("DEFICIENCY_PROGRESS_NOTE", "PROGRESS_NOTE", "OPEN", self.WHY),),
            self.REQUESTED,
            (
                *self.REQUESTED,
                (
                    "DEFICIENCY_EXTENSION_DECIDE",
                    "EXTENSION_DECIDED",
                    "OPEN",
                    {**self.WHY, "decision": "DENIED"},
                ),
            ),
            (
                (
                    "DEFICIENCY_ESCALATION_ACKNOWLEDGE",
                    "ESCALATION_ACKNOWLEDGED",
                    "OPEN",
                    {**self.WHY, "action_plan": "Synthetic.", "acknowledgement_until": 2},
                ),
            ),
            (
                (
                    "DEFICIENCY_EMPTY_SCOPE_CLOSE",
                    "EMPTY_SCOPE_CLOSED",
                    "CLOSED_UNVERIFIABLE",
                    self.WHY,
                ),
            ),
            (
                *self.CORRECTED,
                ("DEFICIENCY_SCOPE_EXPAND", "SCOPE_EXPANDED", "PENDING_VERIFICATION", self.WHY),
            ),
            (("DEFICIENCY_CHECKS_SUSPEND", "CHECKS_SUSPENDED", "OPEN", self.WHY),),
        ]
        for steps in cases:
            with self.subTest(steps[-1][1]):
                nobody = ["EMT"] if steps[-1][1] not in EMT_MAY else ["VEHICLE_OFFICER"]
                self.takes(self.write(self.asset_problem, *steps, roles=nobody))
                self.takes(self.write(self.vehicle_problem, *steps, roles=["ADMINISTRATOR"]))
                self.refuses(self.write(self.vehicle_problem, *steps, roles=nobody))

    def test_only_an_administrator_closes_and_reopens(self):
        close = (
            "DEFICIENCY_ADMINISTRATOR_CLOSE",
            "ADMINISTRATOR_CLOSED",
            "CLOSED_ADMINISTRATOR",
            self.WHY,
        )
        reopen = ("DEFICIENCY_ADMINISTRATOR_REOPEN", "ADMINISTRATOR_REOPENED", "OPEN", self.WHY)
        for header in (self.asset_problem, self.vehicle_problem):
            for steps in ((close,), (close, reopen)):
                with self.subTest(header=header.pk, event=steps[-1][1]):
                    self.takes(self.write(header, *steps, roles=["ADMINISTRATOR"]))
                    self.refuses(
                        self.write(header, *steps, roles=["SUPERVISOR"]),
                        "only an administrator may close or reopen",
                    )

    def test_an_event_of_a_vehicles_check_is_refused_by_name(self):
        for event_type in (
            "VERIFICATION_CLOSED",
            "VERIFICATION_FAILED",
            "VERIFICATION_REOPENED",
            "REPORTED_IN_ERROR",
            "CORRECTION_NOTICE",
            "REOPENED",
        ):
            with self.subTest(event_type):
                self.refuses(
                    self.write(self.asset_problem, ("CHECK_RECORD", event_type, "OPEN", {})),
                    "a problem on an asset has no checks of a vehicle",
                )

    def test_the_assignee_is_an_active_user_of_the_agency_whatever_the_role(self):
        """MAZ-6. The command checks the group; the database knows no group of the past."""
        plain = self.make_user("plain")
        other = Organization.objects.create(name="Other Agency", station_zone="UTC")
        foreign = type(plain).objects.create(
            organization=other,
            idp_issuer="https://accounts.google.com",
            idp_subject="foreign",
            email="foreign@example.test",
            display_name="Foreign user",
        )
        gone = self.make_user("gone")
        type(gone).objects.filter(pk=gone.pk).update(active=False)
        no_role = type(plain).objects.create(
            organization=self.org,
            idp_issuer="https://accounts.google.com",
            idp_subject="no-role",
            email="no-role@example.test",
            display_name="No built-in role",
        )

        def assign(header, user):
            step = ("DEFICIENCY_ASSIGN", "ASSIGNED", "OPEN", {"assignee": user})
            return self.write(header, step, roles=["SUPERVISOR"])

        self.takes(assign(self.asset_problem, no_role))
        self.refuses(assign(self.vehicle_problem, no_role), "not an active Crew")
        for user in (gone, foreign):
            self.refuses(assign(self.asset_problem, user), "not an active user")
        self.refuses(
            lambda: self.problem(**self.pin(self.monitor[0]), assignee=gone), "not an active user"
        )


class ScopeAndSuspensionTests(AssetProblemDatabaseCase):
    def setUp(self):
        super().setUp()
        self.asset_id, (self.power, self.leads) = self.monitor
        self.header_row = self.problem([self.power], **self.pin(self.asset_id))

    def suspend(self, *rows, header=None, **extra):
        stamp = self.stamp("DEFICIENCY_CHECKS_SUSPEND")
        event = self.event(
            header or self.header_row,
            stamp,
            "CHECKS_SUSPENDED",
            "OPEN",
            "OPEN",
            explanation="Synthetic.",
        )
        return [
            CheckSuspension.objects.create(
                deficiency=header or self.header_row,
                deficiency_event=event,
                action="START",
                **{"instance_key": NO_INSTANCE, **row, **extra},
                **stamp,
            )
            for row in rows
        ]

    def test_a_check_of_an_asset_is_suspended_once(self):
        self.takes(lambda: self.suspend(self.power, self.leads))
        with transaction.atomic():
            self.suspend(self.power)
        self.refuses(lambda: self.suspend(self.power), "already suspended")
        self.takes(lambda: self.suspend(self.leads))
        self.refuses(lambda: self.suspend(self.pump[1][0]), "vehicle of its deficiency")
        self.refuses(lambda: self.suspend(self.leads, vehicle=self.vehicles[0]))
        self.refuses(lambda: self.suspend(self.leads, instance_key=str(uuid4())))

    def end(self, start, row):
        stamp = self.stamp("DEFICIENCY_CHECK_SUSPENSION_END")
        event = self.event(
            self.header_row,
            stamp,
            "SUSPENSION_ENDED",
            "OPEN",
            "OPEN",
            explanation="Synthetic.",
            suspensions_ended=[str(start.pk)],
        )
        CheckSuspension.objects.create(
            deficiency=self.header_row,
            deficiency_event=event,
            action="END",
            prior_suspension=start,
            instance_key=NO_INSTANCE,
            **row,
            **stamp,
        )

    def test_an_end_repeats_the_item_of_its_start(self):
        with transaction.atomic():
            (start,) = self.suspend(self.power)
        self.takes(lambda: self.end(start, self.power))
        self.refuses(lambda: self.end(start, self.leads))

    def correct(self, *rows, header=None):
        """Start work and record a correction whose scope is `rows`."""
        header = header or self.header_row
        self.event(
            header, self.stamp("DEFICIENCY_START_WORK"), "WORK_STARTED", "OPEN", "IN_PROGRESS"
        )
        stamp = self.stamp("DEFICIENCY_CORRECTION_RECORDED")
        event = self.event(
            header, stamp, "CORRECTION_RECORDED", "IN_PROGRESS", "PENDING_VERIFICATION"
        )
        for row in rows:
            VerificationScopeRow.objects.create(
                deficiency=header,
                correction_event=event,
                instance_key=NO_INSTANCE,
                required_after=stamp["recorded_at"],
                scope_revision=1,
                **row,
                **stamp,
            )
        return event

    def test_a_scope_holds_the_problems_own_items(self):
        self.takes(lambda: self.correct(self.power))
        self.refuses(lambda: self.correct(self.leads))
        self.refuses(lambda: self.correct(self.power, self.power), "verscope_revision_asset_item")
        named = self.problem(**self.leads)
        self.takes(lambda: self.correct(self.leads, header=named))
        self.refuses(lambda: self.correct(self.power, header=named))

    def test_a_correction_may_name_a_newer_version_but_a_carried_row_may_not(self):
        """EQC-5: the item keeps its identity in a newer version of the checklist."""
        named = self.problem(**self.leads)
        power, leads = self.edited(self.asset_id, [self.power, self.leads])
        for row in (self.power, power):
            self.takes(lambda row=row: self.correct(row))
        self.takes(lambda: self.correct(leads, header=named))
        self.takes(lambda: self.expand(leads))
        self.refuses(lambda: self.expand(leads, carried_as=power), "time or revision is invalid")

    def expand(self, *rows, carried_as=None):
        correction = self.correct(self.power)
        stamp = self.stamp("DEFICIENCY_SCOPE_EXPAND")
        event = self.event(
            self.header_row,
            stamp,
            "SCOPE_EXPANDED",
            "PENDING_VERIFICATION",
            "PENDING_VERIFICATION",
            explanation="Synthetic.",
        )
        shared = {"deficiency": self.header_row, "instance_key": NO_INSTANCE, **stamp}
        for row in rows:
            DeficiencyScopeExpansion.objects.create(event=event, **row, **shared)
        carried = VerificationScopeRow.objects.get(deficiency=self.header_row, scope_revision=1)
        for row, after in (
            (carried_as or self.power, carried.required_after),
            *((row, stamp["recorded_at"]) for row in rows),
        ):
            VerificationScopeRow.objects.create(
                correction_event=correction, required_after=after, scope_revision=2, **row, **shared
            )

    def test_a_scope_grows_by_an_added_item_of_the_same_asset(self):
        self.takes(lambda: self.expand(self.leads))
        self.refuses(lambda: self.expand(self.pump[1][0]))
        self.refuses(lambda: self.expand(self.leads, self.leads))


class InstalledRuleTests(AssetProblemDatabaseCase):
    def test_an_undo_is_refused_while_a_problem_is_about_an_asset(self):
        with connection.schema_editor() as editor:
            for rules in (RULES, LINKS):
                rules.refuse_reverse_with_rows(None, editor)
        self.problem(**self.pin(self.monitor[0]))
        for rules in (RULES, LINKS):
            with self.assertRaisesRegex(RuntimeError, "about an asset"):
                with connection.schema_editor() as editor:
                    rules.refuse_reverse_with_rows(None, editor)

    def test_each_changed_trigger_is_the_one_installed(self):
        changed = {**RULES.CHANGED, **{name: new for name, (_old, new) in LINKS.CHANGED.items()}}
        with connection.cursor() as cursor:
            for name, text in changed.items():
                with self.subTest(name):
                    cursor.execute(f"SHOW CREATE TRIGGER `{name}`")
                    body = cursor.fetchone()[2]
                    start = "FOR EACH ROW"
                    self.assertEqual(
                        body[body.index(start) :].split(), text[text.index(start) :].split()
                    )
