"""A purge of a maintenance file is of its own stored file (SPEC 19.0.0 PHO-11, issue #809).

The key from the shared purge outbox to the maintenance file, and the two shared triggers that
check a purge against its owner, as 0001 has them for an incident file.
"""

import importlib

from django.db import migrations, router

from cya.core.role_widening import replace_trigger

LINKS = importlib.import_module("cya.module_links.migrations.0001_database_rules")
KEY = "cya_photopurge_fk_04"
FILE = (
    "EXISTS (SELECT 1 FROM `maintenance_file` f WHERE {id}f.organization_id=NEW.organization_id "
    "AND f.stored_file_id=NEW.stored_file_id)"
)
# trigger: (the text to widen, what is put before it)
WIDENED = {
    "cya_photo_purge_outbox_bi": (
        "OR (NEW.incident_file_id IS NOT NULL",
        "OR (NEW.maintenance_file_id IS NOT NULL AND r.command_type='MAINTENANCE_FILE_PURGE'\n"
        f"             AND {FILE.format(id='f.id=NEW.maintenance_file_id AND ')})\n         ",
    ),
    "cya_stored_file_event_bi": (
        "OR (r.command_type='PROPERTY_INCIDENT_FILE_PURGE'",
        f"OR (r.command_type='MAINTENANCE_FILE_PURGE' AND {FILE.format(id='')})\n         ",
    ),
}


def _widen(name):
    old, (text, added) = LINKS.FULL[name], WIDENED[name]
    if old.count(text) != 1:
        raise RuntimeError(f"{name} text changed")
    return replace_trigger(name, old, old.replace(text, added + text))


def refuse_reverse_with_rows(apps, schema_editor):
    if not router.allow_migrate(schema_editor.connection.alias, "cya_module_links"):
        return
    with schema_editor.connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM `photo_purge_outbox` "
            "WHERE `maintenance_file_id` IS NOT NULL)"
        )
        if cursor.fetchone()[0]:
            raise RuntimeError(
                "cannot reverse cya_module_links while a maintenance file is purged (issue #809)"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_deficiencies", "0003_maintenance_file_purge_delivery"),
        ("cya_maintenance", "0010_work_file_rules"),
        ("cya_module_links", "0005_work_vendors"),
    ]

    operations = [
        migrations.RunSQL(
            sql=f"ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `{KEY}` FOREIGN KEY "
            "(`organization_id`,`maintenance_file_id`) REFERENCES `maintenance_file` "
            "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
            # MariaDB keeps the key's index. Without the column it would hold the name with other
            # columns, and applying this again would fail.
            reverse_sql=[
                f"ALTER TABLE `photo_purge_outbox` DROP FOREIGN KEY `{KEY}`",
                f"DROP INDEX IF EXISTS `{KEY}` ON `photo_purge_outbox`",
            ],
        ),
        *(_widen(name) for name in WIDENED),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
