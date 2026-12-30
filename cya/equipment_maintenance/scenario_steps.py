"""Step bindings for the scenarios of equipment checks (SPEC §23 AC-74 to AC-77, issue #845).

Each scenario is a class with one method for each of its steps, in
``cya.equipment_maintenance.tests``. The first step builds the case; its clean-up undoes the
settings, and the scenario's own test flushes the data.
"""

from importlib import import_module

from cya.testing.scenarios import CATALOG_PATH, STEPS, _catalog_steps, _read_json

CASES = {
    "AC-74": "scenario_checklists.ChecklistScenario",
    "AC-75": "scenario_schedules.ScheduleScenario",
    "AC-76": "scenario_problems.ProblemScenario",
    "AC-77": "scenario_agencies.AgencyScenario",
}


def _bind(name, criterion, path):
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

    return step


_catalog = _read_json(CATALOG_PATH)["cases"]
for _criterion, _path in CASES.items():
    for _name in _catalog_steps(_catalog[_criterion], _criterion):
        _bind(_name, _criterion, _path)
