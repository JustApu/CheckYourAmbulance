"""Stored files may be PDF documents for property incidents (SPEC PHO-10, issue #617).

- stored_file.kind admits PDF beside JPEG. A PDF is kept unaltered and has no pixel size, so
  width and height become nullable: required (1 to 2048) for a JPEG, null for a PDF.
- cya_stored_file_bi from 0006 also admits a stored file written by the property incident file
  command, PROPERTY_INCIDENT_FILE_ADD; a deficiency photo command may still write only a JPEG.
- Reversing is refused while a PDF stored file exists (the guard is last, so it runs first).
"""

import importlib

from django.db import migrations, models

from cya.core.role_widening import replace_trigger

_RULES = importlib.import_module("cya.deficiencies.migrations.0006_photo_storage_rules")

TRIGGER = "cya_stored_file_bi"
OLD_COMMAND = "AND r.recorded_at=NEW.recorded_at AND r.command_type='DEFICIENCY_PHOTO_ADD')"
NEW_COMMAND = (
    "AND r.recorded_at=NEW.recorded_at AND ((r.command_type='DEFICIENCY_PHOTO_ADD'"
    " AND NEW.kind='JPEG') OR r.command_type='PROPERTY_INCIDENT_FILE_ADD'))"
)
OLD_TRIGGER = next(sql for sql in _RULES.FORWARD if f"CREATE TRIGGER `{TRIGGER}`" in sql)
assert OLD_TRIGGER.count(OLD_COMMAND) == 1, "cya_stored_file_bi changed since 0006"
NEW_TRIGGER = OLD_TRIGGER.replace(OLD_COMMAND, NEW_COMMAND)


def refuse_reverse_with_documents(apps, schema_editor):
    """A PDF row cannot satisfy the JPEG-only CHECKs that reversing restores."""
    stored_file = apps.get_model("cya_deficiencies", "StoredFile")
    if stored_file.objects.using(schema_editor.connection.alias).filter(kind="PDF").exists():
        raise RuntimeError("cannot reverse stored file documents while a PDF stored file exists")


class Migration(migrations.Migration):
    dependencies = [("cya_deficiencies", "0010_vehicle_officer")]

    operations = [
        migrations.RemoveConstraint(model_name="storedfile", name="storedfile_kind"),
        migrations.RemoveConstraint(model_name="storedfile", name="storedfile_width"),
        migrations.RemoveConstraint(model_name="storedfile", name="storedfile_height"),
        migrations.AlterField(
            model_name="storedfile",
            name="width",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AlterField(
            model_name="storedfile",
            name="height",
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddConstraint(
            model_name="storedfile",
            constraint=models.CheckConstraint(
                condition=models.Q(kind__in=("JPEG", "PDF")), name="storedfile_kind"
            ),
        ),
        migrations.AddConstraint(
            model_name="storedfile",
            constraint=models.CheckConstraint(
                condition=models.Q(kind="JPEG", width__gte=1, width__lte=2048)
                | models.Q(kind="PDF", width__isnull=True),
                name="storedfile_width",
            ),
        ),
        migrations.AddConstraint(
            model_name="storedfile",
            constraint=models.CheckConstraint(
                condition=models.Q(kind="JPEG", height__gte=1, height__lte=2048)
                | models.Q(kind="PDF", height__isnull=True),
                name="storedfile_height",
            ),
        ),
        replace_trigger(TRIGGER, OLD_TRIGGER, NEW_TRIGGER),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_documents),
    ]
