"""Drop a comparison that checks nothing from the provisioning request update trigger (#506).

The trigger checks the console's cancel and retry (Queued to Cancelled, Failed to Queued; SPEC
TEN-10) with "e.actor_kind = 'SYSTEM_ADMIN' AND e.actor_id = e.actor_id AND EXISTS (an active
system administrator s WHERE s.id = e.actor_id)". The middle term compares the event's column
with itself, so it is always true: the old migration 0020 (#499) passed the event's own column
where the insert trigger passes NEW.requested_by_id, and the reset (#501) carried it over.

SPEC TEN-10 lets any system administrator cancel a queued request or retry a Failed one, not only
the one who submitted it, and provisioning_requests checks only that the acting administrator is
active. The rest of the condition already requires that, so the term is removed and nothing else
changes: no change the trigger accepted before is refused now, or the other way round.

The trigger is the table's only BEFORE UPDATE trigger, so recreating it keeps the firing order.
Its text is 0002_database_rules's with that one term removed; reversing restores 0002's text.
"""

import importlib

from django.db import migrations

RULES = importlib.import_module("cya.routing.migrations.0002_database_rules")

NAME = "cya_routing_provisioning_request_bu"
DEAD = "e.actor_kind = 'SYSTEM_ADMIN' AND e.actor_id = e.actor_id AND EXISTS"
FIXED = "e.actor_kind = 'SYSTEM_ADMIN' AND EXISTS"

BEFORE = RULES.TRIGGERS[NAME]
if BEFORE.count(DEAD) != 1:
    raise RuntimeError(f"0002_database_rules's {NAME} is not the text this migration changes")
AFTER = BEFORE.replace(DEAD, FIXED)


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0002_database_rules"),
    ]

    operations = [
        migrations.RunSQL(
            sql=[f"DROP TRIGGER IF EXISTS `{NAME}`", AFTER],
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{NAME}`", BEFORE],
        ),
    ]
