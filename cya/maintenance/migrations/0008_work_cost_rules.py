"""Database rules of work costs and vendors (SPEC 19.0.0 MCS-1, MVN-1, issue #809)."""

import importlib

from django.db import migrations
from django.db.models import Q

RULES = importlib.import_module("cya.maintenance.migrations.0004_maintenance_rule_rules")


def _uuid(column):
    return f"CHECK (cast(`{column}` as char charset binary) regexp {RULES.UUID})"


CONSTRAINTS = (
    (
        "maintenance_work_line",
        "maint_work_l_version_org_fk",
        "FOREIGN KEY (`organization_id`,`version_id`) REFERENCES `maintenance_work_version` "
        "(`organization_id`,`id`) ON DELETE RESTRICT ON UPDATE RESTRICT",
        True,
    ),
    ("maintenance_work_line", "cya_maint_work_l_id_uuid", _uuid("id"), False),
    (
        "maintenance_work_version",
        "cya_maint_work_v_vendor_id_uuid",
        _uuid("vendor_id"),
        False,
    ),
    ("maintenance_work_draft", "cya_maint_work_d_vendor_id_uuid", _uuid("vendor_id"), False),
    (
        "maintenance_work_draft",
        "cya_maint_work_d_costs",
        "CHECK (json_type(`costs`) = 'OBJECT')",
        False,
    ),
)
TRIGGERS = {
    "cya_maintenance_work_line_bi": RULES._insert(
        "maintenance_work_line",
        # Written with its version, before any later one.
        RULES._refuse(
            "NOT EXISTS (SELECT 1 FROM maintenance_work_version v "
            "WHERE v.id=NEW.version_id AND v.organization_id=NEW.organization_id "
            "AND NOT EXISTS (SELECT 1 FROM maintenance_work_version n "
            "WHERE n.work_id=v.work_id AND n.revision>v.revision))",
            "work costs belong to the newest version",
        )
        + RULES._refuse(
            "NEW.kind<>'PART' AND EXISTS (SELECT 1 FROM maintenance_work_line p "
            "WHERE p.version_id=NEW.version_id AND p.kind=NEW.kind)",
            "work has one cost of each kind besides parts",
        ),
    ),
    **{
        f"cya_maintenance_work_line_{suffix}": f"CREATE TRIGGER `cya_maintenance_work_line_{suffix}` "
        f"BEFORE {event} ON `maintenance_work_line` FOR EACH ROW "
        "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
        for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
    },
}


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias

    def rows(name):
        return apps.get_model("cya_maintenance", name).objects.using(alias)

    if (
        rows("MaintenanceWorkLine").exists()
        or rows("MaintenanceWorkVersion").filter(vendor_id__isnull=False).exists()
        or rows("MaintenanceWorkDraft").filter(~Q(costs={}) | Q(vendor_id__isnull=False)).exists()
    ):
        raise RuntimeError("cannot reverse work costs and vendors while records use them")


class Migration(migrations.Migration):
    dependencies = [("cya_maintenance", "0007_work_costs")]

    operations = [
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{name}` {definition}"
                for table, name, definition, _is_key in CONSTRAINTS
            ],
            reverse_sql=[
                f"ALTER TABLE `{table}` DROP {'FOREIGN KEY' if is_key else 'CONSTRAINT'} `{name}`"
                for table, name, _definition, is_key in reversed(CONSTRAINTS)
            ],
        ),
        migrations.RunSQL(
            sql=list(TRIGGERS.values()),
            reverse_sql=[f"DROP TRIGGER IF EXISTS `{name}`" for name in reversed(TRIGGERS)],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
