"""An Administrator may purge a removed incident file (SPEC PHO-10, PHO-7; issue #617 part B2).

- property_incident_file_event admits PURGE beside REMOVE: a removal is the file's first event, a
  purge its second, so a file is purged once and only after it is removed.
- A purge is PROPERTY_INCIDENT_FILE_PURGE's event for that file. Restore replay (FS-8) records a
  purge, and the removal its snapshot predates, as the named service worker.photo_purge_restore
  with no user, as for deficiency photos (deficiencies 0006 and 0009); actor_user becomes
  nullable and the event gains service_identity and job_key.
- The column only becomes nullable. Django's own ALTER would restate it without its ascii_bin
  collation, which its foreign keys refuse, so the change is written out (as in seals 0004).
- Reversing is refused while a purge or a service-recorded event exists (the guard is last, so
  it runs first).
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models

from cya.core.role_widening import replace_trigger

_rules = importlib.import_module("cya.inventory.migrations.0059_property_incident_file_rules")

REMOVE = "PROPERTY_INCIDENT_FILE_REMOVE"
PURGE = "PROPERTY_INCIDENT_FILE_PURGE"
RESTORE_WORKER = "worker.photo_purge_restore"

_ACTOR_NULL = (
    "ALTER TABLE `property_incident_file_event` MODIFY `actor_user_id` char(36) "
    "CHARACTER SET ascii COLLATE ascii_bin NULL"
)
_ACTOR_NOT_NULL = (
    "ALTER TABLE `property_incident_file_event` MODIFY `actor_user_id` char(36) "
    "CHARACTER SET ascii COLLATE ascii_bin NOT NULL"
)

FILE_EVENT_TRIGGER = rf"""CREATE TRIGGER `cya_property_incident_fevt_bi` BEFORE INSERT
ON `property_incident_file_event`
FOR EACH ROW BEGIN
IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id
 AND r.organization_id=NEW.organization_id
 AND r.recorded_at=NEW.recorded_at AND r.operation_id=NEW.operation_id
 AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.file_id'))=NEW.file_id
 AND ((NEW.event_type='REMOVE' AND r.command_type='{REMOVE}')
   OR (NEW.event_type='PURGE' AND r.command_type='{PURGE}'))
 AND ((NEW.actor_user_id IS NOT NULL AND NEW.service_identity='' AND NEW.job_key=''
       AND r.actor_user_id=NEW.actor_user_id
       AND r.service_identity IS NULL AND r.job_key IS NULL)
   OR (NEW.actor_user_id IS NULL AND NEW.service_identity='{RESTORE_WORKER}'
       AND NEW.job_key<>'' AND r.actor_user_id IS NULL
       AND r.service_identity <=> NEW.service_identity AND r.job_key <=> NEW.job_key)))
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file event attribution mismatch';
END IF;
IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM property_incident_file_event e
 WHERE e.file_id=NEW.file_id)
THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'incident file event sequence mismatch'; END IF;
END"""


def refuse_reverse_with_purges(apps, schema_editor):
    """The old rules admit neither a purge nor an event without a user."""
    alias = schema_editor.connection.alias
    event = apps.get_model("cya_inventory", "PropertyIncidentFileEvent")
    rows = event._default_manager.using(alias)
    if rows.filter(event_type="PURGE").exists() or rows.filter(actor_user__isnull=True).exists():
        raise RuntimeError(
            "cannot reverse incident file purges while property_incident_file_event holds a "
            "purge or a service-recorded event; restore a backup or rebuild the database instead"
        )
    receipt = apps.get_model("cya_core", "CommandReceipt")
    if receipt.objects.using(alias).filter(command_type=PURGE).exists():
        raise RuntimeError(
            "cannot reverse incident file purges while command receipts of their command exist; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_inventory", "0059_property_incident_file_rules"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="propertyincidentfileevent", name="property_incident_fevt_seq"
        ),
        migrations.RemoveConstraint(
            model_name="propertyincidentfileevent", name="property_incident_fevt_type"
        ),
        migrations.AddField(
            model_name="propertyincidentfileevent",
            name="job_key",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.AddField(
            model_name="propertyincidentfileevent",
            name="service_identity",
            field=models.CharField(blank=True, default="", max_length=200),
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(sql=[_ACTOR_NULL], reverse_sql=[_ACTOR_NOT_NULL]),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="propertyincidentfileevent",
                    name="actor_user",
                    field=models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfileevent",
            constraint=models.CheckConstraint(
                condition=models.Q(event_type="REMOVE", sequence=1)
                | models.Q(event_type="PURGE", sequence=2),
                name="property_incident_fevt_seq",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentfileevent",
            constraint=models.CheckConstraint(
                condition=models.Q(event_type__in=("REMOVE", "PURGE")),
                name="property_incident_fevt_type",
            ),
        ),
        replace_trigger(
            "cya_property_incident_fevt_bi", _rules.FILE_EVENT_TRIGGER, FILE_EVENT_TRIGGER
        ),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_purges),
    ]
