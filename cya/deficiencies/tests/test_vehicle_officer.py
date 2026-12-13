"""The Vehicle Officer on deficiencies (SPEC 15.6.0, issue #535): commands and database rules.

A Vehicle Officer assigns, sets deadlines, starts work, updates dependencies and adds notes only
on deficiencies whose pinned category revision is vehicle-related, may be an assignee, and
requests extensions only on deficiencies assigned to them. cya_deficiency_event_bi repeats these
rules, so a write that bypassed the commands is refused too.
"""

from datetime import timedelta
from uuid import uuid4

from django.db import DatabaseError, transaction
from django.utils import timezone

from cya.authorization.commands import change_role
from cya.checklists.tests.support import ids
from cya.core.audit_commands import CommandDenied
from cya.core.audit_repository import append_receipt
from cya.deficiencies.commands import assign_deficiency, set_deadline, start_work
from cya.deficiencies.dependency import add_progress_note
from cya.deficiencies.models import DeficiencyCategory, DeficiencyEvent
from cya.deficiencies.tests.support import DeficiencyCase


class VehicleOfficerCase(DeficiencyCase):
    def setUp(self):
        super().setUp()
        self.fleet = DeficiencyCategory.objects.create(
            organization=self.org,
            stable_category_id=str(uuid4()),
            revision=1,
            label="Synthetic vehicle",
            supply_related=False,
            vehicle_related=True,
            effective_at=self.now - timedelta(days=1),
        )
        self.officer = self.make_user("vehicle-officer")
        self.grant(self.officer, "VEHICLE_OFFICER")
        change_role(  # the Vehicle Officer alone, without the initial Crew role
            organization_id=str(self.org.pk),
            actor_id=str(self.admin.pk),
            target_id=str(self.officer.pk),
            role="CREW",
            action="REVOKE",
            **ids(),
        )
        self.mechanical_id = self.failed().body["deficiency_ids"][0]
        self.vehicle_id = self.failed(self.siren, create=self.new_fields(self.fleet)).body[
            "deficiency_ids"
        ][0]

    def newest(self, deficiency_id):
        return str(
            DeficiencyEvent.objects.filter(deficiency_id=deficiency_id).latest("sequence").pk
        )

    def args(self, deficiency_id, actor=None, **extra):
        return {
            "deficiency_id": deficiency_id,
            "expected_event_id": self.newest(deficiency_id),
            **self.context(actor or self.officer),
            **extra,
        }


class VehicleOfficerCommandTests(VehicleOfficerCase):
    def test_lifecycle_commands_are_allowed_only_on_vehicle_related_deficiencies(self):
        for deficiency_id in (self.mechanical_id,):
            with self.assertRaises(CommandDenied):
                assign_deficiency(assignee_id=str(self.crew.pk), **self.args(deficiency_id))
            with self.assertRaises(CommandDenied):
                set_deadline(
                    deadline=timezone.now() + timedelta(days=2), **self.args(deficiency_id)
                )
            with self.assertRaises(CommandDenied):
                start_work(**self.args(deficiency_id))
            with self.assertRaises(CommandDenied):
                add_progress_note(note="Synthetic note", **self.args(deficiency_id))
        assign_deficiency(assignee_id=str(self.crew.pk), **self.args(self.vehicle_id))
        set_deadline(deadline=timezone.now() + timedelta(days=2), **self.args(self.vehicle_id))
        add_progress_note(note="Synthetic note", **self.args(self.vehicle_id))
        start_work(**self.args(self.vehicle_id))

    def test_a_supply_officer_is_still_refused_on_a_vehicle_related_deficiency(self):
        with self.assertRaises(CommandDenied):
            assign_deficiency(
                assignee_id=str(self.crew.pk), **self.args(self.vehicle_id, actor=self.supply)
            )

    def test_a_vehicle_officer_may_be_the_assignee(self):
        assign_deficiency(
            assignee_id=str(self.officer.pk), **self.args(self.mechanical_id, actor=self.supervisor)
        )


class VehicleOfficerGuardTests(VehicleOfficerCase):
    """The database trigger accepts a Vehicle Officer snapshot only where SPEC 3.3 does."""

    def event(self, deficiency_id, roles, command_type="DEFICIENCY_ASSIGN", **overrides):
        last = DeficiencyEvent.objects.filter(deficiency_id=deficiency_id).latest("sequence")
        with transaction.atomic():
            receipt = append_receipt(
                organization=self.org,
                operation_id=str(uuid4()),
                actor_user=self.officer,
                command_type=command_type,
                request_digest="0" * 64,
                response_status=201,
                response_body={"code": "SYNTHETIC"},
                correlation_id=str(uuid4()),
            )
            fields = {
                "organization_id": self.org.pk,
                "deficiency_id": deficiency_id,
                "sequence": last.sequence + 1,
                "predecessor_event": last,
                "event_type": "ASSIGNED",
                "from_status": "OPEN",
                "to_status": "OPEN",
                "assignee": self.crew,
                "command": receipt,
                "recorded_at": receipt.recorded_at,
                "actor_user": self.officer,
                "actor_roles_at_time": roles,
                **overrides,
            }
            return DeficiencyEvent.objects.create(**fields)

    def test_a_vehicle_officer_snapshot_is_accepted_only_for_a_vehicle_related_category(self):
        for roles in (["VEHICLE_OFFICER"], ["SUPPLY_OFFICER", "VEHICLE_OFFICER"]):
            with self.subTest(roles=roles):
                with self.assertRaises(DatabaseError), transaction.atomic():
                    self.event(self.mechanical_id, roles)
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.event(self.vehicle_id, ["SUPPLY_OFFICER"])
        self.event(self.vehicle_id, ["VEHICLE_OFFICER"])

    def test_the_assignee_may_hold_only_the_vehicle_officer_role(self):
        self.event(self.vehicle_id, ["SUPERVISOR"], assignee=self.officer)

    def test_the_role_snapshot_admits_five_roles_and_no_unknown_one(self):
        every = ["CREW", "SUPERVISOR", "SUPPLY_OFFICER", "VEHICLE_OFFICER", "ADMINISTRATOR"]
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.event(self.vehicle_id, [*every, "EMT"])  # six codes: Crew and EMT are one role
        with self.assertRaises(DatabaseError), transaction.atomic():
            self.event(self.vehicle_id, ["VEHICLE_OFFICER", "FLEET_MANAGER"])
        self.event(self.vehicle_id, every)


class VehicleOfficerPhotoRoleCheckTests(VehicleOfficerCase):
    """The photo records (issue #343) take a Vehicle Officer snapshot of up to five roles."""

    def test_each_photo_role_check_admits_the_vehicle_officer(self):
        from django.db import connection

        tables = (
            "stored_file",
            "deficiency_photo",
            "deficiency_photo_event",
            "stored_file_event",
            "photo_purge_outbox",
            "photo_purge_delivery",
        )
        with connection.cursor() as cursor:
            for table in tables:
                with self.subTest(table=table):
                    cursor.execute(
                        "SELECT CHECK_CLAUSE FROM information_schema.CHECK_CONSTRAINTS "
                        "WHERE CONSTRAINT_SCHEMA=DATABASE() AND TABLE_NAME=%s "
                        "AND CONSTRAINT_NAME=%s",
                        [table, f"cya_{table}_roles"],
                    )
                    (clause,) = cursor.fetchone()
                    self.assertIn("VEHICLE_OFFICER", clause)
                    self.assertIn("<= 5", clause)
