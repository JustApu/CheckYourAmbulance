"""Let a time-zone change append schedule revisions (SPEC 15.1.0 TIME-5; issue #481).

cya_schedule_rule_bi also accepts a receipt of command type SCHEDULE_ZONE_CHANGE, but only the
operator's zone-change command's (no user, service identity operator.zone_change,
cya.schedules.zone_change). Every other rule of the trigger is unchanged: the revision order, the
effective instant after every earlier revision's, and the zone equal to the organization's, which
that command sets first in the same transaction.
"""

from importlib import import_module

from django.db import migrations

previous = import_module("cya.schedules.migrations.0003_schedule_command_type_guards")

ANCHOR = "AND c.command_type IN ('SCHEDULE_PUBLISH', 'SCHEDULE_SEED'))"
ZONE_CHANGE = (
    "AND (c.command_type IN ('SCHEDULE_PUBLISH', 'SCHEDULE_SEED')\n"
    "          OR (c.command_type = 'SCHEDULE_ZONE_CHANGE' AND c.actor_user_id IS NULL\n"
    "            AND BINARY c.service_identity = 'operator.zone_change')))"
)


def trigger_sql():
    sql = previous.SCHEDULE_RULE_INSERT_NEW
    if sql.count(ANCHOR) != 1:
        raise ValueError("schedule guard anchor moved")
    return sql.replace(ANCHOR, ZONE_CHANGE)


class Migration(migrations.Migration):
    dependencies = [
        ("cya_schedules", "0003_schedule_command_type_guards"),
    ]

    operations = [
        migrations.RunSQL(
            sql=["DROP TRIGGER IF EXISTS cya_schedule_rule_bi", trigger_sql()],
            reverse_sql=[
                "DROP TRIGGER IF EXISTS cya_schedule_rule_bi",
                previous.SCHEDULE_RULE_INSERT_NEW,
            ],
        ),
    ]
