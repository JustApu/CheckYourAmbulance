"""Maintenance permission grants (SPEC 19.0.0 MAZ-1 to MAZ-3, issue #806)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

FOREIGN_KEYS = (
    ("maint_grant_role_org_fk", "custom_role_id", "custom_role"),
    ("maint_grant_command_org_fk", "command_id", "command_receipt"),
    ("maint_grant_actor_org_fk", "actor_user_id", "user"),
    ("maint_grant_prior_org_fk", "prior_grant_id", "maintenance_grant"),
)
CHECKS = (
    (
        "cya_maint_grant_uuid",
        "cast(`id` as char charset binary) regexp "
        "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'",
    ),
    (
        "cya_maint_grant_roles",
        "json_type(`actor_roles_at_time`) = 'ARRAY' and json_length(`actor_roles_at_time`) <= 6 "
        'and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER",'
        '"ADMINISTRATOR"]\',`actor_roles_at_time`)',
    ),
    ("cya_maint_grant_custom_roles", "json_type(`actor_custom_roles_at_time`) = 'ARRAY'"),
)
# One revision at a time per role, module and group; an active custom role; and the receipt of the
# command that wrote it: an Administrator's change, or the starting grants of MAZ-2.
INSERT_RULE = """CREATE TRIGGER `cya_maintenance_grant_bi` BEFORE INSERT ON `maintenance_grant`
FOR EACH ROW BEGIN
  DECLARE expected_revision INT;
  SELECT COALESCE(MAX(g.revision),0)+1 INTO expected_revision FROM maintenance_grant g
    WHERE g.organization_id=NEW.organization_id AND BINARY g.module=BINARY NEW.module
      AND BINARY g.`group`=BINARY NEW.`group` AND g.built_in_role <=> NEW.built_in_role
      AND g.custom_role_id <=> NEW.custom_role_id;
  IF NEW.revision <> expected_revision THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance grant revision mismatch';
  END IF;
  IF NEW.revision>1 AND NOT EXISTS (SELECT 1 FROM maintenance_grant p
    WHERE p.id=NEW.prior_grant_id AND p.organization_id=NEW.organization_id
      AND BINARY p.module=BINARY NEW.module AND BINARY p.`group`=BINARY NEW.`group`
      AND p.built_in_role <=> NEW.built_in_role AND p.custom_role_id <=> NEW.custom_role_id
      AND p.revision=NEW.revision-1) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance grant prior revision mismatch';
  END IF;
  IF NEW.custom_role_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM custom_role c
    WHERE c.id=NEW.custom_role_id AND c.organization_id=NEW.organization_id AND c.active=1) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'inactive custom role cannot receive grants';
  END IF;
  IF NOT EXISTS (SELECT 1 FROM command_receipt r
    WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id
      AND r.recorded_at=NEW.recorded_at
      AND ((NEW.actor_user_id IS NOT NULL AND r.actor_user_id=NEW.actor_user_id
            AND r.service_identity IS NULL AND r.command_type='MAINTENANCE_GRANT_SET')
        OR (NEW.actor_user_id IS NULL AND r.actor_user_id IS NULL
            AND r.service_identity='maintenance.access.bootstrap'
            AND r.command_type='MAINTENANCE_ACCESS_BOOTSTRAP'))) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'maintenance grant receipt attribution mismatch';
  END IF;
END"""
APPEND_ONLY = tuple(
    f"CREATE TRIGGER `cya_maintenance_grant_{suffix}` BEFORE {event} ON `maintenance_grant` "
    "FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'"
    for suffix, event in (("bu", "UPDATE"), ("bd", "DELETE"))
)


def refuse_reverse_with_rows(apps, schema_editor):
    model = apps.get_model("cya_maintenance", "MaintenanceGrant")
    if model.objects.using(schema_editor.connection.alias).exists():
        raise RuntimeError("cannot reverse the maintenance grants while the table holds rows")


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_authorization", "0004_custom_roles"),
        ("cya_core", "0005_inventory_expiry_scope"),
    ]

    operations = [
        migrations.CreateModel(
            name="MaintenanceGrant",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                ("module", models.CharField(max_length=32)),
                ("group", models.CharField(max_length=20)),
                ("built_in_role", models.CharField(max_length=30, null=True)),
                ("effect", models.CharField(max_length=5)),
                ("revision", models.PositiveIntegerField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to="cya_core.commandreceipt"
                    ),
                ),
                (
                    "custom_role",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="maintenance_grants",
                        to="cya_authorization.customrole",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, to="cya_accounts.organization"
                    ),
                ),
                (
                    "prior_grant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_maintenance.maintenancegrant",
                    ),
                ),
            ],
            options={
                "db_table": "maintenance_grant",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="maint_grant_org_id"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("built_in_role__isnull", False), ("custom_role__isnull", True)
                            ),
                            models.Q(
                                ("built_in_role__isnull", True), ("custom_role__isnull", False)
                            ),
                            _connector="OR",
                        ),
                        name="maint_grant_one_role",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "built_in_role__in",
                                (
                                    "CREW",
                                    "SUPERVISOR",
                                    "SUPPLY_OFFICER",
                                    "VEHICLE_OFFICER",
                                    "ADMINISTRATOR",
                                ),
                            ),
                            ("built_in_role__isnull", True),
                            _connector="OR",
                        ),
                        name="maint_grant_role",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("module__in", ("vehicle_maintenance", "equipment_maintenance"))
                        ),
                        name="maint_grant_module",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "group__in",
                                (
                                    "view",
                                    "record_work",
                                    "manage_rules",
                                    "costs",
                                    "contracts",
                                    "manage_equipment",
                                ),
                            )
                        ),
                        name="maint_grant_group",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("group", "manage_equipment"), _negated=True),
                            ("module", "equipment_maintenance"),
                            _connector="OR",
                        ),
                        name="maint_grant_equipment_only",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("effect__in", ("ALLOW", "NONE"))),
                        name="maint_grant_effect",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("prior_grant__isnull", True), ("revision", 1)),
                            models.Q(("prior_grant__isnull", False), ("revision__gt", 1)),
                            _connector="OR",
                        ),
                        name="maint_grant_prior_revision",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `maintenance_grant` ADD CONSTRAINT `{name}` FOREIGN KEY "
                f"(`organization_id`,`{column}`) REFERENCES `{table}` (`organization_id`,`id`) "
                "ON DELETE RESTRICT ON UPDATE RESTRICT"
                for name, column, table in FOREIGN_KEYS
            ],
            reverse_sql=[
                f"ALTER TABLE `maintenance_grant` DROP FOREIGN KEY `{name}`"
                for name, _column, _table in reversed(FOREIGN_KEYS)
            ],
        ),
        migrations.RunSQL(
            sql=[
                f"ALTER TABLE `maintenance_grant` ADD CONSTRAINT `{name}` CHECK ({rule})"
                for name, rule in CHECKS
            ],
            reverse_sql=[
                f"ALTER TABLE `maintenance_grant` DROP CONSTRAINT `{name}`"
                for name, _rule in reversed(CHECKS)
            ],
        ),
        migrations.RunSQL(
            sql=[INSERT_RULE, *APPEND_ONLY],
            reverse_sql=[
                f"DROP TRIGGER IF EXISTS `cya_maintenance_grant_{suffix}`"
                for suffix in ("bd", "bu", "bi")
            ],
        ),
        # The reverse guard is last, so it runs first.
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
