"""A contract may own maintenance files (SPEC 19.0.0 MCO-1, PHO-11; issue #813).

The file keeps its table, commands, archive and purge; only its owner is new, with what the file
is about. Reversing is refused while a contract has a file.
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models

from cya.core.role_widening import replace_trigger

FILES = importlib.import_module("cya.maintenance.migrations.0010_work_file_rules")
OLD = FILES.TRIGGERS["cya_maintenance_file_bi"]
_CHANGES = (
    # Each file is numbered and counted with those of the same record.
    (
        "(f.draft_id=NEW.draft_id OR ",
        "(f.contract_id=NEW.contract_id OR f.draft_id=NEW.draft_id OR ",
        2,
    ),
)
NEW = OLD
for _old, _new, _count in _CHANGES:
    if NEW.count(_old) != _count:
        raise RuntimeError("cya_maintenance_file_bi text changed")
    NEW = NEW.replace(_old, _new)
if not NEW.rstrip().endswith("END"):
    raise RuntimeError("cya_maintenance_file_bi text changed")
NEW = (
    NEW.rstrip()[: -len("END")]
    + FILES._refuse(
        "NEW.contract_id IS NOT NULL AND EXISTS (SELECT 1 FROM maintenance_contract_version v "
        "WHERE v.contract_id=NEW.contract_id AND v.event='ENDED')",
        "a contract that ended takes no files",
    )
    + "END"
)
KEY = "maint_file_contract_org_fk"


def refuse_reverse_with_files(apps, schema_editor):
    files = apps.get_model("cya_maintenance", "MaintenanceFile").objects
    if files.using(schema_editor.connection.alias).filter(contract__isnull=False).exists():
        raise RuntimeError("cannot reverse the files of contracts while there are any")


class Migration(migrations.Migration):
    dependencies = [("cya_maintenance", "0015_contract_rules")]

    operations = [
        migrations.RemoveConstraint(model_name="maintenancefile", name="maint_file_one_owner"),
        migrations.AddField(
            model_name="maintenancefile",
            name="contract",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="files",
                to="cya_maintenance.maintenancecontract",
            ),
        ),
        migrations.AddField(
            model_name="maintenancefile",
            name="about",
            field=models.CharField(blank=True, default="", max_length=7),
        ),
        migrations.AddConstraint(
            model_name="maintenancefile",
            constraint=models.UniqueConstraint(
                fields=("contract", "sequence"), name="maint_file_con_seq"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancefile",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    draft__isnull=False, work__isnull=True, contract__isnull=True, about=""
                )
                | models.Q(draft__isnull=True, work__isnull=False, contract__isnull=True, about="")
                | models.Q(
                    draft__isnull=True,
                    work__isnull=True,
                    contract__isnull=False,
                    about__in=("vehicle", "asset", "both"),
                ),
                name="maint_file_one_owner",
            ),
        ),
        migrations.RunSQL(
            sql=f"ALTER TABLE `maintenance_file` ADD CONSTRAINT `{KEY}` FOREIGN KEY "
            "(`organization_id`,`contract_id`) REFERENCES `maintenance_contract` "
            "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
            # MariaDB keeps the key's index, which would stop the key being added again.
            reverse_sql=[
                f"ALTER TABLE `maintenance_file` DROP FOREIGN KEY `{KEY}`",
                f"DROP INDEX IF EXISTS `{KEY}` ON `maintenance_file`",
            ],
        ),
        replace_trigger("cya_maintenance_file_bi", OLD, NEW),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_files),
    ]
