"""AC-76, failed equipment checks, service status and retirement, as a scenario (issue #845)."""

from datetime import date
from functools import partial

from cya.checks.models import CheckEvent, CheckRecord
from cya.core import expiry_warnings
from cya.core.audit_commands import CommandDenied
from cya.deficiencies import closure, commands, service
from cya.deficiencies.commands import DeficiencyError
from cya.deficiencies.models import Deficiency
from cya.equipment_maintenance.tests.scenario_base import EquipmentScenario, condition, expiration
from cya.maintenance import assets, problems, rules, work
from cya.maintenance.due_list import due_items
from cya.maintenance.rules import RuleText, Start
from cya.maintenance.subjects import ASSET_SCOPE
from cya.maintenance.work import WorkText
from cya.operations.models import VehicleStatusEvent

OUT, IN = "OUT_OF_SERVICE", "IN_SERVICE"


class ProblemScenario(EquipmentScenario):
    # Setup ----------------------------------------------------------------------------------------

    def monitor_on_ambulance_with_schedule_and_rule(self):
        self.monitor_id = self.new_asset("MONITOR-3", "Cardiac monitor 3")
        self.pins = self.publish_items(
            self.monitor_id, [condition(name) for name in ("Power", "Leads", "Printer")]
        )
        self.plan(self.monitor_id, "2030-02-01 00:00")
        self.put_on("2030-02-01 01:00", self.monitor_id, self.vehicles[1])
        self.run_as(
            self.admin,
            rules.create_rule,
            asset_id=self.monitor_id,
            text=RuleText(name="Yearly calibration", time_amount=1, time_unit="years"),
            start=Start(date(2029, 1, 31)),
        )

    def boat_with_expiring_flares(self):
        self.boat = self.new_asset("BOAT-1", "Rescue boat 1")
        self.flares = self.publish_items(self.boat, [expiration("Flares")])["Flares"]
        # Flares dated 21 February, 20 days ahead.
        self.flare_check = self.check_at(
            "2030-02-01 09:00", self.flares, outcome="PASSED", observed_date="2030-02-21"
        )["check_id"]
        expiry_warnings.set_expiry_warnings(
            scope=expiry_warnings.EQUIPMENT_MAINTENANCE, days=[30, 7], **self.context(self.admin)
        )

    def asset_with_open_problem_and_asset_without_checklist(self):
        self.retiring = self.new_asset("PUMP-5", "Suction pump")
        self.pump = self.publish_items(self.retiring, [condition("Case")])["Case"]
        self.plan(self.retiring, "2030-02-01 00:00")
        _check, self.pump_problem = self.fail_at("2030-02-01 07:00", self.pump)
        self.bare = self.new_asset("LADDER-1", "Ladder")

    # Actions --------------------------------------------------------------------------------------

    def statuses(self):
        """The service status of the monitor and what is recorded of its vehicle's."""
        events = VehicleStatusEvent.objects.filter(vehicle=self.vehicles[1])
        return self.record_of(self.monitor_id).status, events.count()

    def fail_pass_repair_verify_and_invalidate(self):
        before = self.statuses()
        _check, self.problem_id = self.fail_at("2030-02-02 07:00", self.pins["Power"])
        self.status_changes = (before, self.statuses())
        self.check_at("2030-02-02 07:10", self.pins["Power"])
        self.steps = [self.status(self.problem_id)]
        self.repair_at("2030-02-02 07:20", self.problem_id)
        self.steps.append(self.status(self.problem_id))
        with self.clock("2030-02-02 07:30"):
            self.verify_problem(self.problem_id, self.pins["Power"])
        self.steps.append(self.status(self.problem_id))
        # In a second run the Failed check is invalidated.
        failed, self.second_problem = self.fail_at("2030-02-02 07:40", self.pins["Leads"])
        with self.clock("2030-02-02 07:50"):
            self.invalidate(failed)
        self.after_invalidation = self.status(self.second_problem)

    def link_work_to_asset_problem(self):
        def seen():
            return self.status(self.second_problem), self.last(self.second_problem)

        before = seen()
        with self.clock("2030-02-02 10:00"):
            work_id = self.run_as(
                self.admin,
                work.post_work,
                asset_id=self.monitor_id,
                text=WorkText(
                    kind="REPAIR",
                    performed_at=self.moment("2030-02-02 09:00"),
                    description="Leads replaced",
                    performed_by="Synthetic shop",
                    rule_ids=(),
                ),
            ).body["work_id"]
            self.run_as(
                self.admin,
                problems.link_problem,
                scope=ASSET_SCOPE,
                work_id=work_id,
                problem_id=self.second_problem,
            )
        own, _vehicles = problems.problems_of_asset_work(self.admin, work_id)
        self.linked = [row["id"] for row in own]
        self.around_work = (before, seen())

    def set_status(self, clock, status):
        self.on_record(
            assets.set_equipment_asset_status,
            clock,
            self.monitor_id,
            status=status,
            reason="Synthetic",
        )

    def mark_out_of_service_and_back(self):
        """Out of service over the due times of 3 and 4 February."""
        self.deadline = self.moment("2030-02-04 00:00")
        with self.clock("2030-02-02 11:00"):
            self.do(commands.set_deadline, self.second_problem, deadline=self.deadline)
        self.set_status("2030-02-02 12:00", OUT)
        self.kept_check = self.check_at("2030-02-03 09:00", self.pins["Printer"])
        self.while_out = {
            day: self.words(f"2030-02-0{day} 08:30", self.pins["Power"], f"2030-02-0{day} 07:00")
            for day in (2, 3, 4)
        }
        self.listed_out = self.listed("2030-02-04 09:00")
        self.deadline_out = self.governing_deadline()
        self.set_status("2030-02-04 12:00", IN)

    def governing_deadline(self):
        state = service.extension_state(str(self.org.pk), self.second_problem, about_asset=True)
        return state["governing_deadline"]

    def listed(self, clock):
        """The asset's rules in the list of due maintenance."""
        found = due_items(
            self.org, scope=ASSET_SCOPE, at=self.moment(clock), subject_id=self.monitor_id
        )
        return [item.version.name for item in found]

    def retire_check_and_restore(self):
        retire, restore = assets.retire_equipment_asset, assets.restore_equipment_asset
        self.on_record(retire, "2030-02-02 12:00", self.retiring, reason="Worn", user=self.admin)
        with self.clock("2030-02-03 07:00"):
            self.retired_code = None
            try:
                self.passes(self.pump)
            except Exception as error:  # noqa: BLE001 - the assert says which refusal is right
                self.retired_code = getattr(error, "code", repr(error))
        self.retired_state = self.asset_state("2030-02-03 07:30", self.retiring)
        self.retired_owes = self.words("2030-02-03 07:30", self.pump, "2030-02-03 07:00")
        self.retired_problem = self.status(self.pump_problem)
        self.retired_pages = [
            self.page(name, self.retiring)
            for name in ("equipment-asset", "equipment-checklist", "equipment-maintenance-asset")
        ]
        self.on_record(restore, "2030-02-05 12:00", self.retiring, reason="Found", user=self.admin)

    def pass_expiration_date(self):
        problems_before = Deficiency.all_subjects.filter(asset_id=self.boat).count()
        [before] = CheckRecord.all_subjects.filter(asset_id=self.boat).values()
        self.dates = {
            day: [each.state for each in self.asset_state(f"{day} 09:00", self.boat).dates]
            for day in ("2030-02-01", "2030-02-21", "2030-02-22")
        }
        [after] = CheckRecord.all_subjects.filter(asset_id=self.boat).values()
        self.date_effects = (
            Deficiency.all_subjects.filter(asset_id=self.boat).count() - problems_before,
            before == after,
        )

    def report_problem_without_checklist(self):
        with self.clock("2030-02-02 08:00"):
            self.bare_problem = self.report(asset_id=self.bare)
        with self.clock("2030-02-02 09:00"):
            self.bare_repair = self.refusal(
                lambda: self.repair_at("2030-02-02 09:00", self.bare_problem), DeficiencyError
            )
        self.bare_open = self.status(self.bare_problem)

    def close(self, command, problem_id, user):
        """The status that this closure gives the problem, or None when it is denied."""
        with self.clock("2030-02-03 12:00"):
            try:
                self.do(command, problem_id, user, explanation="Synthetic")
            except CommandDenied:
                return None
        return self.status(problem_id)

    def remove_item_with_open_problem(self):
        """Two items with a Failed check; the repair of the second is recorded before both go."""
        asset_id = self.new_asset("BAG-1", "Oxygen bag")
        names = ("Case", "Gauge", "Hose")
        pins = self.publish_items(asset_id, [condition(name) for name in names])
        self.gauge_check, self.gauge_problem = self.fail_at("2030-02-02 07:00", pins["Gauge"])
        _check, self.hose_problem = self.fail_at("2030-02-02 07:05", pins["Hose"])
        with self.clock("2030-02-02 08:00"):
            self.do(commands.assign_deficiency, self.gauge_problem, assignee_id=str(self.crew.pk))
            self.do(commands.start_work, self.gauge_problem)
        self.repair_at("2030-02-02 08:10", self.hose_problem)
        with self.clock("2030-02-02 09:00"):
            self.publish_items(asset_id, [condition("Case")])
        self.closed = [
            self.close(closure.close_empty_scope, self.gauge_problem, self.supervisor),
            self.close(closure.close_administrator, self.hose_problem, self.supervisor),
            self.close(closure.close_administrator, self.hose_problem, self.admin),
        ]
        with self.clock("2030-02-03 13:00"):
            self.corrected = self.correct_check(
                self.gauge_check, outcome="PASSED", explanation="Read the wrong gauge"
            )["check_id"]

    # Asserts --------------------------------------------------------------------------------------

    def asset_failure_changes_no_status(self):
        before, after = self.status_changes
        self.assertEqual(before[0], IN)
        self.assertEqual(before, after)
        problem = Deficiency.all_subjects.get(pk=self.problem_id)
        self.assertEqual((str(problem.asset_id), problem.vehicle_id), (self.monitor_id, None))
        self.assertEqual(problem.severity_version.code, "CRITICAL")

    def later_pass_leaves_problem_open(self):
        self.assertEqual(self.steps[0], "OPEN")

    def verification_closes_asset_problem(self):
        self.assertEqual(self.steps[1:], ["PENDING_VERIFICATION", "CLOSED_VERIFIED"])

    def invalidation_leaves_problem_open(self):
        self.assertEqual(self.after_invalidation, "OPEN")

    def work_changes_no_problem(self):
        before, after = self.around_work
        self.assertEqual(before, after)
        self.assertEqual(self.linked, [self.second_problem])

    def out_of_service_due_times_exempt(self):
        """The due time already satisfied stays so; the next one after the return counts."""
        self.assertEqual(self.while_out, {2: "SATISFIED", 3: "EXEMPT", 4: "EXEMPT"})
        kept = CheckRecord.all_subjects.get(pk=self.kept_check["check_id"])
        self.assertEqual(kept.outcome, "PASSED")
        power = self.pins["Power"]
        for day, state in ((3, "EXEMPT"), (4, "EXEMPT"), (5, "DUE")):
            with self.subTest(day=day):
                self.assertEqual(
                    self.words("2030-02-05 07:30", power, f"2030-02-0{day} 07:00"), state
                )
        [due] = self.asset_state("2030-02-05 07:30", self.monitor_id).due
        self.assertEqual((due.due_at, due.left), (self.moment("2030-02-05 07:00"), 3))
        self.assertEqual(self.asset_state("2030-02-04 12:30", self.monitor_id).due, ())

    def maintenance_stays_listed_out_of_service(self):
        self.assertEqual(self.listed_out, ["Yearly calibration"])
        self.assertEqual(self.deadline_out, self.deadline)

    def retired_asset_owes_nothing(self):
        self.assertEqual(self.retired_code, "ASSET_RETIRED")
        self.assertEqual((self.retired_state.due, self.retired_owes), ((), None))
        self.assertEqual(self.retired_problem, "OPEN")
        for page in self.retired_pages:
            self.assertContains(page, "Suction pump")
        for day in (3, 4, 5):
            with self.subTest(day=day):
                owed = self.words("2030-02-05 12:30", self.pump, f"2030-02-0{day} 07:00")
                self.assertIn(owed, (None, "MISSED") if day == 3 else (None,))
        self.assertEqual(self.asset_state("2030-02-05 12:30", self.retiring).due, ())
        self.assertEqual(self.words("2030-02-06 07:30", self.pump, "2030-02-06 07:00"), "DUE")

    def expiration_is_warning_only(self):
        self.assertEqual(
            self.dates,
            {"2030-02-01": ["expiring"], "2030-02-21": ["expiring"], "2030-02-22": ["expired"]},
        )
        self.assertEqual(self.date_effects, (0, True))

    def empty_scope_closed_explicitly(self):
        self.assertEqual((self.bare_repair, self.bare_open), ("EMPTY_SCOPE", "IN_PROGRESS"))
        close = partial(self.close, closure.close_empty_scope, self.bare_problem)
        self.assertEqual(
            [close(user) for user in (self.crew, self.supervisor)], [None, "CLOSED_UNVERIFIABLE"]
        )

    def unverifiable_problem_closed_explicitly(self):
        """Before its repair a user with *manage checks* may close it; after it, only an
        Administrator."""
        self.assertEqual(self.closed, ["CLOSED_UNVERIFIABLE", None, "CLOSED_ADMINISTRATOR"])

    def earlier_check_still_correctable(self):
        row = CheckRecord.all_subjects.get(pk=self.corrected)
        self.assertEqual(row.outcome, "PASSED")
        event = CheckEvent.objects.get(replacement_check=row)
        self.assertEqual(str(event.root_check_id), self.gauge_check)
