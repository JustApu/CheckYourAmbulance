"""Step bindings for the scenarios of equipment checks (SPEC §23 AC-74 to AC-77, issue #845).

Each scenario is a class with one method for each of its steps, in
``cya.maintenance.tests.equipment_scenarios``. The first step builds the case; its clean-up undoes
the settings, and the test that runs the scenario flushes the data.
"""

from importlib import import_module

from cya.testing.installed import require_full_install_for_tests
from cya.testing.scenarios import STEPS, load_scenarios

CASES = {
    "AC-74": "checklists.ChecklistScenario",
    "AC-75": "schedules.ScheduleScenario",
    "AC-76": "problems.ProblemScenario",
    "AC-77": "agencies.AgencyScenario",
    "EX-equipment-checks-end-to-end": "end_to_end.EndToEndScenario",
}


def _bind(name, path):
    module, _, case_name = path.rpartition(".")

    @STEPS.register(name)
    def step(ctx):
        if "equipment" not in ctx:
            require_full_install_for_tests()  # they use every module
            found = import_module(f"cya.maintenance.tests.equipment_scenarios.{module}")
            case = getattr(found, case_name)("run")
            ctx["cleanups"].append(case.doCleanups)
            case.setUp()
            ctx["equipment"] = case
        getattr(ctx["equipment"], name)()


for _scenario in load_scenarios():
    if _scenario.scenario_id in CASES:
        for _name in _scenario.steps:
            _bind(_name, CASES[_scenario.scenario_id])
