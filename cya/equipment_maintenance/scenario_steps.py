"""Step bindings for the scenarios of equipment checks (SPEC §23 AC-74 to AC-77, issue #845).

Each scenario is a class with one method for each of its steps, in
``cya.equipment_maintenance.tests``. The first step builds the case; its clean-up undoes the
settings, and the test that runs the scenario flushes the data.
"""

from importlib import import_module

from cya.testing.scenarios import STEPS, load_scenarios

CASES = {
    "AC-74": "scenario_checklists.ChecklistScenario",
    "AC-75": "scenario_schedules.ScheduleScenario",
    "AC-76": "scenario_problems.ProblemScenario",
    "AC-77": "scenario_agencies.AgencyScenario",
    "EX-equipment-checks-end-to-end": "scenario_end_to_end.EndToEndScenario",
}


def _bind(name, path):
    module, _, case_name = path.rpartition(".")

    @STEPS.register(name)
    def step(ctx):
        if "equipment" not in ctx:
            found = import_module(f"cya.equipment_maintenance.tests.{module}")
            case = getattr(found, case_name)("run")
            ctx["cleanups"].append(case.doCleanups)
            case.setUp()
            ctx["equipment"] = case
        getattr(ctx["equipment"], name)()


for _scenario in load_scenarios():
    if _scenario.scenario_id in CASES:
        for _name in _scenario.steps:
            _bind(_name, CASES[_scenario.scenario_id])
