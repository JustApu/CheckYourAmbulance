"""A maintenance file's purge can be delivered (SPEC 19.0.0 PHO-11, PHO-7; issue #809).

The reverse needs no guard of its own: a delivered purge has an outbox row, and
cya_stored_files.0003 refuses to go back while a maintenance file's exists.
"""

import importlib

from django.db import migrations

from cya.core.role_widening import replace_trigger

NAME = "cya_photo_purge_delivery_bi"
RULES = importlib.import_module("cya.deficiencies.migrations.0002_database_rules_reset")
_INCIDENT = "(o.incident_file_id IS NOT NULL AND r.command_type='PROPERTY_INCIDENT_FILE_PURGE')"
if RULES.TRIGGERS[NAME].count(_INCIDENT) != 1:
    raise RuntimeError(f"{NAME} text changed")
TRIGGER = RULES.TRIGGERS[NAME].replace(
    _INCIDENT,
    f"{_INCIDENT} OR (o.maintenance_file_id IS NOT NULL"
    " AND r.command_type='MAINTENANCE_FILE_PURGE')",
)


class Migration(migrations.Migration):
    dependencies = [
        ("cya_deficiencies", "0002_database_rules_reset"),
        ("cya_stored_files", "0003_maintenance_file_owner"),
    ]

    operations = [replace_trigger(NAME, RULES.TRIGGERS[NAME], TRIGGER)]
