"""Database rules for the archive and legal-hold tables (SPEC 10.12 IRP-5, issue #606): the
organization-scoped keys, the recorded-actor checks and the append-only triggers."""

from django.db import migrations

from cya.core.audit_guard_operation import SyncAuditTargetGuard

# (table, constraint prefix)
TABLES = (
    ("inventory_archive_rule", "inv_arch_rule"),
    ("archive_event", "archive_evt"),
    ("legal_hold", "legal_hold"),
)
ROLES = '\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\''
UUID = "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"


def _forward():
    statements = []
    for table, prefix in TABLES:
        for column, target, suffix in (
            ("actor_user_id", "user", "actor_org_fk"),
            ("command_id", "command_receipt", "command_org_fk"),
        ):
            statements.append(
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_{suffix}` FOREIGN KEY "
                f"(`organization_id`,`{column}`) REFERENCES `{target}` (`organization_id`,`id`) "
                "ON DELETE RESTRICT ON UPDATE RESTRICT"
            )
        for suffix, condition in (
            ("uuid", f"cast(`id` as char charset binary) regexp {UUID}"),
            ("custom", "json_type(`actor_custom_roles_at_time`) = 'ARRAY'"),
            (
                "roles",
                "json_type(`actor_roles_at_time`) = 'ARRAY' and "
                "json_length(`actor_roles_at_time`) <= 6 and "
                f"json_contains({ROLES},`actor_roles_at_time`)",
            ),
        ):
            statements.append(
                f"ALTER TABLE `{table}` ADD CONSTRAINT `{prefix}_{suffix}` CHECK ({condition})"
            )
        for event, suffix in (("UPDATE", "bu"), ("DELETE", "bd")):
            statements.append(
                f"CREATE TRIGGER `cya_{table}_{suffix}` BEFORE {event} ON `{table}` FOR EACH ROW "
                "SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'archive history is append-only'"
            )
    return statements


def _reverse():
    statements = []
    for table, prefix in reversed(TABLES):
        statements += [f"DROP TRIGGER IF EXISTS `cya_{table}_{suffix}`" for suffix in ("bd", "bu")]
        statements += [
            f"ALTER TABLE `{table}` DROP CONSTRAINT `{prefix}_{suffix}`"
            for suffix in ("roles", "custom", "uuid")
        ]
        statements += [
            f"ALTER TABLE `{table}` DROP FOREIGN KEY `{prefix}_{suffix}`"
            for suffix in ("command_org_fk", "actor_org_fk")
        ]
    return statements


def refuse_reverse_with_rows(apps, schema_editor):
    alias = schema_editor.connection.alias
    for name in ("InventoryArchiveRule", "ArchiveEvent", "LegalHold"):
        if apps.get_model("cya_inventory", name)._default_manager.using(alias).exists():
            raise RuntimeError("cannot reverse while archive history holds rows (issue #606)")


class Migration(migrations.Migration):
    dependencies = [("cya_inventory", "0003_inventory_archive")]

    operations = [
        migrations.RunSQL(sql=_forward(), reverse_sql=_reverse()),
        SyncAuditTargetGuard(),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
