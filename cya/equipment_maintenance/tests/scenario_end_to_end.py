"""Equipment checks from the checklist to the repair, as one end-to-end scenario (issue #845)."""

from cya.authorization.inventory_bootstrap import bootstrap_inventory_access
from cya.checklists.models import Item
from cya.checks.commands import record_check
from cya.checks.models import CheckRecord
from cya.deficiencies.models import Deficiency
from cya.equipment_maintenance import check_templates
from cya.equipment_maintenance.tests.scenario_base import (
    EquipmentScenario,
    condition,
    count,
    expiration,
    measurement,
)
from cya.inspections.commands import end_session, open_or_join_session
from cya.inventory import property as property_assets
from cya.maintenance import assets
from cya.routing.modules import EQUIPMENT_MAINTENANCE, INVENTORY, VEHICLE_CHECKS

OUT, IN = "OUT_OF_SERVICE", "IN_SERVICE"
DUE = "2030-02-01 07:00"


class EndToEndScenario(EquipmentScenario):
    def equipment_agency_with_three_modules(self):
        self.enterContext(self.using(VEHICLE_CHECKS, EQUIPMENT_MAINTENANCE, INVENTORY))
        bootstrap_inventory_access(str(self.org.pk))
        self.second, self.fourth = self.vehicles
        present = Item.objects.create(organization=self.org, label="Monitor present")
        self.present = str(present.pk)
        self.vehicle_version = self.published_version([self.spec(present)])
        self.monitor_id = self.new_asset("MONITOR-3", "Cardiac monitor 3")
        self.in_inventory(self.monitor_id)
        self.move_in_inventory("2030-01-31 08:00", self.second)
        self.boat = self.new_asset("BOAT-1", "Rescue boat 1")
        self.on_record(
            assets.move_equipment_asset,
            "2030-01-31 08:00",
            self.boat,
            user=self.admin,
            place_kind="NAMED",
            place_name="Dock",
        )
        self.template_id = self.run_as(
            self.admin,
            check_templates.save_template,
            name="Cardiac monitor",
            items=[
                condition("Case"),
                count("Cables", 4, "cables"),
                measurement("Battery", "%", minimum="80"),
                expiration("Pads"),
            ],
            schedule={
                "repeat": "daily",
                "every": None,
                "weekdays": [],
                "due_time": self.moment(DUE).time(),
                "window_seconds": 3600,
                "grace_seconds": 3600,
            },
        ).body["template_id"]

    def move_in_inventory(self, clock, vehicle):
        self.on_record(
            property_assets.move_asset,
            clock,
            self.monitor_id,
            user=self.admin,
            place_kind="VEHICLE",
            vehicle_id=str(vehicle.pk),
        )

    def supervisor_sets_up_two_checklists(self):
        with self.clock("2030-02-01 00:00"):
            self.run_as(
                self.supervisor,
                check_templates.apply_template,
                template_id=self.template_id,
                expected_revision=1,
                asset_ids=[self.monitor_id],
                skipped={},
                first_date=self.moment(DUE).date(),
            )
        self.pins = self.pins_of(self.monitor_id)
        self.hull = self.publish_items(self.boat, [condition("Hull")], user=self.supervisor)["Hull"]

    def two_people_check_monitor_and_ambulance(self):
        self.first = self.check_at("2030-02-01 06:40", self.pins["Case"])["check_id"]
        self.short, self.problem_id = self.fail_at(
            "2030-02-01 06:40", self.pins["Cables"], actor=self.partner, quantity=3
        )
        with self.clock("2030-02-01 06:45"):
            session_id = open_or_join_session(
                vehicle_id=str(self.second.pk),
                template_id=str(self.template.pk),
                **self.context(self.crew),
            ).body["session_id"]
            open_or_join_session(
                vehicle_id=str(self.second.pk),
                template_id=str(self.template.pk),
                **self.context(self.partner),
            )
            record_check(
                vehicle_id=str(self.second.pk),
                item_id=self.present,
                checklist_version_id=self.vehicle_version,
                outcome="PASSED",
                session_id=session_id,
                **self.context(self.crew),
            )
        with self.clock("2030-02-01 06:50"):
            self.inspection = end_session(session_id=session_id, **self.context(self.crew)).body

    def move_monitor_repair_and_verify(self):
        self.move_in_inventory("2030-02-01 09:00", self.fourth)
        self.moved_problem = self.status(self.problem_id)
        self.repair_at("2030-02-01 09:30", self.problem_id)
        self.repaired_problem = self.status(self.problem_id)
        with self.clock("2030-02-01 10:00"):
            self.verified = self.verify_problem(
                self.problem_id,
                self.pins["Cables"],
                outcome=None,
                quantity=4,
                basis_check_id=self.short,
            )["check_id"]

    def leave_two_items_until_next_day(self):
        self.left = {
            clock: {name: self.words(clock, pin, DUE) for name, pin in self.pins.items()}
            for clock in ("2030-02-01 08:01", "2030-02-02 05:59", "2030-02-02 06:00")
        }
        self.monitor_state = self.asset_state("2030-02-01 12:00", self.monitor_id)

    def crew_finds_hull_of_boat_failed(self):
        _check, self.hull_problem = self.fail_at("2030-02-01 15:00", self.hull)
        self.boat_status = self.record_of(self.boat).status

    def supervisor_changes_service_status(self):
        def out(asset_id):
            return self.on_record(
                assets.set_equipment_asset_status,
                "2030-02-01 16:00",
                asset_id,
                status=OUT,
                reason="Hull damaged",
            )

        out(self.boat)
        self.monitor_refused = self.refusal(lambda: out(self.monitor_id))

    # What came of it ------------------------------------------------------------------------------

    def each_asset_has_its_own_checklist(self):
        self.assertEqual(list(self.pins), ["Case", "Cables", "Battery", "Pads"])
        state = self.asset_state("2030-06-01 12:00", self.boat)
        self.assertEqual((state.has_schedule, state.due, state.next_due_at), (False, (), None))

    def problem_is_on_the_monitor_alone(self):
        rows = CheckRecord.all_subjects.in_bulk([self.first, self.short])
        self.assertEqual(rows[self.first].actor_user_id, self.crew.pk)
        self.assertEqual(rows[self.short].actor_user_id, self.partner.pk)
        for name in ("Case", "Cables"):
            self.assertEqual(self.left["2030-02-01 08:01"][name], "SATISFIED")
        problem = Deficiency.all_subjects.get(pk=self.problem_id)
        self.assertEqual((str(problem.asset_id), problem.vehicle_id), (self.monitor_id, None))
        self.assertFalse(Deficiency.objects.exists())  # none on a vehicle
        self.assertEqual(self.inspection["state"], "CLOSED")

    def problem_moves_and_verification_closes_it(self):
        self.assertEqual(
            (self.moved_problem, self.repaired_problem, self.status(self.problem_id)),
            ("OPEN", "PENDING_VERIFICATION", "CLOSED_VERIFIED"),
        )
        made = (self.first, self.short, self.verified)
        rows = CheckRecord.all_subjects.in_bulk(made)
        self.assertEqual(
            [rows[pk].place_vehicle_id for pk in made],
            [self.second.pk, self.second.pk, self.fourth.pk],
        )

    def items_left_become_missed(self):
        for clock, state in (
            ("2030-02-01 08:01", "OVERDUE"),
            ("2030-02-02 05:59", "OVERDUE"),
            ("2030-02-02 06:00", "MISSED"),
        ):
            with self.subTest(clock=clock):
                self.assertEqual(
                    self.left[clock],
                    {"Case": "SATISFIED", "Cables": "SATISFIED", "Battery": state, "Pads": state},
                )
        self.assertIsNone(self.monitor_state.last_checked_at)
        self.assertEqual([due.left for due in self.monitor_state.due], [2])

    def only_a_person_changes_service_status(self):
        problem = Deficiency.all_subjects.get(pk=self.hull_problem)
        self.assertEqual((str(problem.asset_id), self.boat_status), (self.boat, IN))
        self.assertEqual(self.record_of(self.boat).status, OUT)
        self.assertEqual(self.monitor_refused, "ASSET_IN_INVENTORY")
        self.assertEqual(self.record_of(self.monitor_id).status, IN)
