"""Routing purge markers also name maintenance files (SPEC 19.0.0 PHO-11, PHO-7; issue #809).

As 0008 did for incident files: a third owner kind, and the two triggers take its own audit
actions, MAINTENANCE_FILE_PURGE and MAINTENANCE_FILE_ARCHIVE_DELETE. Reversing is refused while a
maintenance file's marker exists.
"""

import importlib

from django.db import migrations, models

from cya.core.role_widening import replace_trigger

OWNER = importlib.import_module("cya.routing.migrations.0008_routing_purge_owner")


def _widened(trigger, alias, action):
    incident = (
        f"OR ({alias}.owner_kind='PROPERTY_INCIDENT_FILE'"
        f" AND e.action='PROPERTY_INCIDENT_FILE_{action}')"
    )
    if trigger.count(incident) != 1:
        raise RuntimeError("a routing purge trigger's text changed")
    return trigger.replace(
        incident,
        f"{incident}\n                        OR ({alias}.owner_kind='MAINTENANCE_FILE'"
        f" AND e.action='MAINTENANCE_FILE_{action}')",
    )


PURGE_TRIGGER = _widened(OWNER.NEW_TRIGGER, "NEW", "PURGE")
DELETION_TRIGGER = _widened(OWNER.NEW_DELETION_TRIGGER, "p", "ARCHIVE_DELETE")


def refuse_reverse_with_maintenance_markers(apps, schema_editor):
    marker = apps.get_model("cya_routing", "RoutingPhotoPurge")
    if (
        marker.objects.using(schema_editor.connection.alias)
        .filter(owner_kind="MAINTENANCE_FILE")
        .exists()
    ):
        raise RuntimeError(
            "cannot reverse routing purge owners while a maintenance file's purge marker exists"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0009_maintenance_modules"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="routingphotopurge",
            name="routing_photopurge_owner_kind",
        ),
        migrations.AddConstraint(
            model_name="routingphotopurge",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("file_kind", "JPEG"), ("owner_kind", "DEFICIENCY_PHOTO")),
                    models.Q(
                        ("file_kind__in", ("JPEG", "PDF")),
                        ("owner_kind__in", ("PROPERTY_INCIDENT_FILE", "MAINTENANCE_FILE")),
                    ),
                    _connector="OR",
                ),
                name="routing_photopurge_owner_kind",
            ),
        ),
        replace_trigger("cya_routing_photo_purge_bi", OWNER.NEW_TRIGGER, PURGE_TRIGGER),
        replace_trigger(
            "cya_routing_photo_purge_archive_deletion_bi",
            OWNER.NEW_DELETION_TRIGGER,
            DELETION_TRIGGER,
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_maintenance_markers),
    ]
