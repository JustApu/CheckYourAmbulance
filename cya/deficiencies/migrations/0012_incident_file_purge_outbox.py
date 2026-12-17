"""The purge outbox also carries property incident files (SPEC PHO-10, PHO-7; issue #617 B2).

- photo_purge_outbox.photo becomes nullable and the outbox gains a nullable one-to-one
  incident_file, kept inside the agency; exactly one of the two is set.
- cya_photo_purge_outbox_bi from 0006 takes each owner's own purge command: a photo's outbox
  comes from DEFICIENCY_PHOTO_PURGE, an incident file's from PROPERTY_INCIDENT_FILE_PURGE and
  names that file's stored file. The restore worker rules are unchanged.
- cya_stored_file_event_bi admits PURGED from PROPERTY_INCIDENT_FILE_PURGE only for an incident
  file's stored file; cya_photo_purge_delivery_bi admits a delivery from the command of its
  outbox's owner.
- The photo column only becomes nullable. Django's own ALTER would restate it without its
  ascii_bin collation, which its foreign keys refuse, so the change is written out.
- Reversing is refused while an incident file's outbox row exists (the guard is last, so it runs
  first).
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models

from cya.core.role_widening import replace_trigger

_RULES = importlib.import_module("cya.deficiencies.migrations.0006_photo_storage_rules")

PHOTO_PURGE = "DEFICIENCY_PHOTO_PURGE"
FILE_PURGE = "PROPERTY_INCIDENT_FILE_PURGE"

_PHOTO_NULL = (
    "ALTER TABLE `photo_purge_outbox` MODIFY `photo_id` char(36) "
    "CHARACTER SET ascii COLLATE ascii_bin NULL"
)
_PHOTO_NOT_NULL = (
    "ALTER TABLE `photo_purge_outbox` MODIFY `photo_id` char(36) "
    "CHARACTER SET ascii COLLATE ascii_bin NOT NULL"
)
INCIDENT_FILE_FK = (
    "ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `cya_photopurge_fk_03` FOREIGN KEY "
    "(`organization_id`,`incident_file_id`) REFERENCES `property_incident_file` "
    "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT"
)


def _old(name):
    return next(sql for sql in _RULES.FORWARD if f"CREATE TRIGGER `{name}`" in sql)


def _swap(text, old, new, name):
    if text.count(old) != 1:
        raise RuntimeError(f"{name} changed since 0006")
    return text.replace(old, new)


_INCIDENT_STORED_FILE = (
    "EXISTS (SELECT 1 FROM `property_incident_file` f WHERE f.id=NEW.incident_file_id"
    " AND f.organization_id=NEW.organization_id AND f.stored_file_id=NEW.stored_file_id)"
)

OUTBOX = "cya_photo_purge_outbox_bi"
OLD_OUTBOX = _old(OUTBOX)
NEW_OUTBOX = _swap(
    OLD_OUTBOX,
    f"AND r.command_type='{PHOTO_PURGE}'",
    f"AND ((NEW.photo_id IS NOT NULL AND r.command_type='{PHOTO_PURGE}')"
    f"\n         OR (NEW.incident_file_id IS NOT NULL AND r.command_type='{FILE_PURGE}'"
    f"\n             AND {_INCIDENT_STORED_FILE}))",
    OUTBOX,
)

STORED_FILE_EVENT = "cya_stored_file_event_bi"
OLD_STORED_FILE_EVENT = _old(STORED_FILE_EVENT)
NEW_STORED_FILE_EVENT = _swap(
    OLD_STORED_FILE_EVENT,
    f"(NEW.event_type<>'PURGED' OR r.command_type='{PHOTO_PURGE}'))",
    f"(NEW.event_type<>'PURGED' OR r.command_type='{PHOTO_PURGE}'"
    f"\n         OR (r.command_type='{FILE_PURGE}' AND EXISTS (SELECT 1 FROM"
    " `property_incident_file` f WHERE f.stored_file_id=NEW.stored_file_id"
    " AND f.organization_id=NEW.organization_id))))",
    STORED_FILE_EVENT,
)

DELIVERY = "cya_photo_purge_delivery_bi"
OLD_DELIVERY = _old(DELIVERY)
NEW_DELIVERY = _swap(
    OLD_DELIVERY,
    f"AND r.recorded_at=NEW.recorded_at AND r.command_type='{PHOTO_PURGE}')",
    "AND r.recorded_at=NEW.recorded_at AND EXISTS (SELECT 1 FROM `photo_purge_outbox` o"
    " WHERE o.id=NEW.outbox_id AND o.organization_id=NEW.organization_id"
    f"\n         AND ((o.photo_id IS NOT NULL AND r.command_type='{PHOTO_PURGE}')"
    f" OR (o.incident_file_id IS NOT NULL AND r.command_type='{FILE_PURGE}'))))",
    DELIVERY,
)


def refuse_reverse_with_incident_purges(apps, schema_editor):
    """The old outbox requires a photo, which an incident file's outbox row has not."""
    outbox = apps.get_model("cya_deficiencies", "PhotoPurgeOutbox")
    if (
        outbox.objects.using(schema_editor.connection.alias)
        .filter(incident_file__isnull=False)
        .exists()
    ):
        raise RuntimeError(
            "cannot reverse the incident file purge outbox while an incident file's purge "
            "exists; restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_deficiencies", "0011_stored_file_documents"),
        ("cya_inventory", "0058_property_incident_file_purge"),
    ]

    operations = [
        migrations.AddField(
            model_name="photopurgeoutbox",
            name="incident_file",
            field=models.OneToOneField(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_inventory.propertyincidentfile",
            ),
        ),
        migrations.SeparateDatabaseAndState(
            database_operations=[
                migrations.RunSQL(sql=[_PHOTO_NULL], reverse_sql=[_PHOTO_NOT_NULL]),
            ],
            state_operations=[
                migrations.AlterField(
                    model_name="photopurgeoutbox",
                    name="photo",
                    field=models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyphoto",
                    ),
                ),
            ],
        ),
        migrations.AddConstraint(
            model_name="photopurgeoutbox",
            constraint=models.CheckConstraint(
                condition=models.Q(photo__isnull=False, incident_file__isnull=True)
                | models.Q(photo__isnull=True, incident_file__isnull=False),
                name="photopurgeout_one_owner",
            ),
        ),
        # Dropping the key keeps the index MariaDB made for it, which stays on organization_id
        # once the column goes and would block the next forward run (error 1061), so it goes too.
        migrations.RunSQL(
            INCIDENT_FILE_FK,
            reverse_sql=[
                "ALTER TABLE `photo_purge_outbox` DROP FOREIGN KEY `cya_photopurge_fk_03`",
                "DROP INDEX IF EXISTS `cya_photopurge_fk_03` ON `photo_purge_outbox`",
            ],
        ),
        replace_trigger(OUTBOX, OLD_OUTBOX, NEW_OUTBOX),
        replace_trigger(STORED_FILE_EVENT, OLD_STORED_FILE_EVENT, NEW_STORED_FILE_EVENT),
        replace_trigger(DELIVERY, OLD_DELIVERY, NEW_DELIVERY),
        # Reverse guard runs first on unapply, so it goes last here.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_incident_purges),
    ]
