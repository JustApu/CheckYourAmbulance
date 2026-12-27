"""A maintenance file may own a stored file and its purge (SPEC 19.0.0 PHO-11, issue #809).

- photo_purge_outbox names a maintenance file as its third possible owner. The foreign key and the
  rule that such a purge is of that owner's own file are in cya_module_links, as for an incident
  file, so an install without it refuses the purge.
- cya_stored_file_bi admits the command that adds a maintenance file.
- Reversing is refused while a maintenance file's stored file or purge exists.
"""

import importlib

from django.db import migrations, models

import cya.accounts.fields
from cya.core.role_widening import replace_trigger

RULES = importlib.import_module("cya.stored_files.migrations.0002_database_rules")
FILE_TRIGGER = RULES.TRIGGERS["cya_stored_file_bi"]
_INCIDENT = "r.command_type='PROPERTY_INCIDENT_FILE_ADD'"
if FILE_TRIGGER.count(_INCIDENT) != 1:
    raise RuntimeError("cya_stored_file_bi text changed")
NEW_FILE_TRIGGER = FILE_TRIGGER.replace(
    _INCIDENT, "r.command_type IN ('PROPERTY_INCIDENT_FILE_ADD','MAINTENANCE_FILE_ADD')"
)
UUID_CHECK = "cya_photo_purge_outbox_maintenance_file_id_uuid"
UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"


def refuse_reverse_with_maintenance_files(apps, schema_editor):
    """The old rules know no maintenance file, so its rows could not have been written."""
    alias = schema_editor.connection.alias
    files = apps.get_model("cya_stored_files", "StoredFile").objects.using(alias)
    outbox = apps.get_model("cya_stored_files", "PhotoPurgeOutbox").objects.using(alias)
    if (
        files.filter(command__command_type="MAINTENANCE_FILE_ADD").exists()
        or outbox.filter(maintenance_file_id__isnull=False).exists()
    ):
        raise RuntimeError("cannot reverse maintenance file owners while a maintenance file exists")


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_stored_files", "0002_database_rules"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="photopurgeoutbox",
            name="photopurgeout_one_owner",
        ),
        migrations.AddField(
            model_name="photopurgeoutbox",
            name="maintenance_file_id",
            field=cya.accounts.fields.IdentityIDField(
                db_collation="ascii_bin", max_length=36, null=True, unique=True
            ),
        ),
        migrations.AddConstraint(
            model_name="photopurgeoutbox",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("incident_file_id__isnull", True),
                        ("maintenance_file_id__isnull", True),
                        ("photo_id__isnull", False),
                    ),
                    models.Q(
                        ("incident_file_id__isnull", False),
                        ("maintenance_file_id__isnull", True),
                        ("photo_id__isnull", True),
                    ),
                    models.Q(
                        ("incident_file_id__isnull", True),
                        ("maintenance_file_id__isnull", False),
                        ("photo_id__isnull", True),
                    ),
                    _connector="OR",
                ),
                name="photopurgeout_one_owner",
            ),
        ),
        migrations.RunSQL(
            sql=f"ALTER TABLE `photo_purge_outbox` ADD CONSTRAINT `{UUID_CHECK}` CHECK "
            f"(cast(`maintenance_file_id` as char charset binary) regexp {UUID})",
            reverse_sql=f"ALTER TABLE `photo_purge_outbox` DROP CONSTRAINT `{UUID_CHECK}`",
        ),
        replace_trigger("cya_stored_file_bi", FILE_TRIGGER, NEW_FILE_TRIGGER),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_maintenance_files),
    ]
