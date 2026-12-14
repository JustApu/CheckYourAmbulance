"""Admit the Vehicle Officer role in the schedule-rule trigger (SPEC 15.6.0, issue #535).

cya_schedule_rule_bi checks the actor's roles itself; it is reinstalled from 0002's text with
VEHICLE_OFFICER admitted and one more role allowed (cya.core.role_widening).
"""

import importlib

from django.db import migrations

from cya.core.role_widening import replace_trigger, widen

_RULES = importlib.import_module("cya.schedules.migrations.0002_database_rules")
TRIGGER = "cya_schedule_rule_bi"


class Migration(migrations.Migration):
    dependencies = [
        ("cya_schedules", "0002_database_rules"),
    ]

    operations = [
        replace_trigger(TRIGGER, _RULES.TRIGGERS[TRIGGER], widen(_RULES.TRIGGERS[TRIGGER])),
    ]
