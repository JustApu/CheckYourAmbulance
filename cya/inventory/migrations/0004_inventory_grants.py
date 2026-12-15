"""Location- and agency-scoped Inventory grant revisions (SPEC 10.5, issue #579)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

PERMISSIONS = (
    "view_stock",
    "withdraw",
    "manage_stock",
    "adjust",
    "manage_storage",
    "manage_access",
    "catalog",
    "financial_view",
    "financial_manage",
    "property",
    "directory",
    "inventory_settings",
    "backdate_beyond_window",
)
ROOT_PERMISSIONS = ("catalog", "directory", "inventory_settings")
BUILTIN_ROLES = ("CREW", "SUPERVISOR", "SUPPLY_OFFICER", "VEHICLE_OFFICER", "ADMINISTRATOR")
UUID = (
    "cast(`id` as char charset binary) regexp "
    "'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'"
)


def refuse_reverse_with_rows(apps, schema_editor):
    model = apps.get_model("cya_inventory", "InventoryGrant")
    if model._default_manager.using(schema_editor.connection.alias).exists():
        raise RuntimeError(
            "cannot reverse Inventory grants while inventory_grant holds rows; "
            "restore a backup or rebuild the database instead"
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_authorization", "0004_custom_roles"),
        ("cya_core", "0003_vehicle_officer_roles"),
        ("cya_inventory", "0003_audit_storage_location_target"),
    ]

    operations = [
        migrations.AddField(
            model_name="storagelocationevent",
            name="actor_custom_roles_at_time",
            field=models.JSONField(default=list),
        ),
        migrations.CreateModel(
            name="InventoryGrant",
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
                ("built_in_role", models.CharField(max_length=30, null=True)),
                ("permission", models.CharField(max_length=32)),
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
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_core.commandreceipt",
                    ),
                ),
                (
                    "custom_role",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="inventory_grants",
                        to="cya_authorization.customrole",
                    ),
                ),
                (
                    "location",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="inventory_grants",
                        to="cya_inventory.storagelocation",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "prior_grant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_inventory.inventorygrant",
                    ),
                ),
            ],
            options={
                "db_table": "inventory_grant",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="inv_grant_org_id"),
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
                        name="inv_grant_one_role",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("built_in_role__in", BUILTIN_ROLES))
                        | models.Q(("built_in_role__isnull", True)),
                        name="inv_grant_role",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("permission__in", PERMISSIONS)),
                        name="inv_grant_permission",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("effect__in", ("ALLOW", "DENY", "NONE"))),
                        name="inv_grant_effect",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="inv_grant_revision"
                    ),
                    models.CheckConstraint(
                        condition=(
                            models.Q(("prior_grant__isnull", True), ("revision", 1))
                            | models.Q(("prior_grant__isnull", False), ("revision__gt", 1))
                        ),
                        name="inv_grant_prior_revision",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("location__isnull", True), ("permission__in", ROOT_PERMISSIONS)
                        )
                        | ~models.Q(("permission__in", ROOT_PERMISSIONS)),
                        name="inv_grant_root_scope",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=[
                "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_role_org_fk` FOREIGN KEY (organization_id,custom_role_id) REFERENCES `custom_role` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_location_org_fk` FOREIGN KEY (organization_id,location_id) REFERENCES `storage_location` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_command_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `inventory_grant` ADD CONSTRAINT `inv_grant_prior_org_fk` FOREIGN KEY (organization_id,prior_grant_id) REFERENCES `inventory_grant` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                f"ALTER TABLE `inventory_grant` ADD CONSTRAINT `cya_inventory_grant_uuid` CHECK ({UUID})",
                'ALTER TABLE `inventory_grant` ADD CONSTRAINT `cya_inventory_grant_roles` CHECK (json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))',
                "ALTER TABLE `inventory_grant` ADD CONSTRAINT `cya_inventory_grant_custom_roles` CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
                "ALTER TABLE `storage_location_event` ADD CONSTRAINT `cya_storage_evt_custom_roles` CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
            ],
            reverse_sql=[
                "ALTER TABLE `inventory_grant` DROP CONSTRAINT `cya_inventory_grant_custom_roles`",
                "ALTER TABLE `storage_location_event` DROP CONSTRAINT `cya_storage_evt_custom_roles`",
                "ALTER TABLE `inventory_grant` DROP CONSTRAINT `cya_inventory_grant_roles`",
                "ALTER TABLE `inventory_grant` DROP CONSTRAINT `cya_inventory_grant_uuid`",
                "ALTER TABLE `inventory_grant` DROP FOREIGN KEY `inv_grant_prior_org_fk`",
                "ALTER TABLE `inventory_grant` DROP FOREIGN KEY `inv_grant_command_org_fk`",
                "ALTER TABLE `inventory_grant` DROP FOREIGN KEY `inv_grant_actor_org_fk`",
                "ALTER TABLE `inventory_grant` DROP FOREIGN KEY `inv_grant_location_org_fk`",
                "ALTER TABLE `inventory_grant` DROP FOREIGN KEY `inv_grant_role_org_fk`",
            ],
        ),
        migrations.RunSQL(
            sql=[
                "CREATE TRIGGER `cya_inventory_grant_bi` BEFORE INSERT ON `inventory_grant` FOR EACH ROW BEGIN DECLARE expected_revision INT; SELECT COALESCE(MAX(g.revision),0)+1 INTO expected_revision FROM inventory_grant g WHERE g.organization_id=NEW.organization_id AND g.built_in_role <=> NEW.built_in_role AND g.custom_role_id <=> NEW.custom_role_id AND g.location_id <=> NEW.location_id AND BINARY g.permission=BINARY NEW.permission; IF NEW.revision <> expected_revision THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'inventory grant revision mismatch'; END IF; IF NEW.revision=1 AND NEW.prior_grant_id IS NOT NULL THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'first inventory grant revision has no prior'; END IF; IF NEW.revision>1 AND NOT EXISTS (SELECT 1 FROM inventory_grant p WHERE p.id=NEW.prior_grant_id AND p.organization_id=NEW.organization_id AND p.built_in_role <=> NEW.built_in_role AND p.custom_role_id <=> NEW.custom_role_id AND p.location_id <=> NEW.location_id AND BINARY p.permission=BINARY NEW.permission AND p.revision=NEW.revision-1) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'inventory grant prior revision mismatch'; END IF; IF NEW.custom_role_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM custom_role c WHERE c.id=NEW.custom_role_id AND c.organization_id=NEW.organization_id AND c.active=1) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'inactive custom role cannot receive grants'; END IF; IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.recorded_at=NEW.recorded_at AND ((NEW.actor_user_id IS NOT NULL AND r.actor_user_id=NEW.actor_user_id AND r.service_identity IS NULL AND r.command_type='INVENTORY_GRANT_SET') OR (NEW.actor_user_id IS NULL AND r.actor_user_id IS NULL AND r.service_identity='inventory.access.bootstrap' AND r.command_type='INVENTORY_ACCESS_BOOTSTRAP'))) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'inventory grant receipt attribution mismatch'; END IF; END",
                "CREATE TRIGGER `cya_inventory_grant_bu` BEFORE UPDATE ON `inventory_grant` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
                "CREATE TRIGGER `cya_inventory_grant_bd` BEFORE DELETE ON `inventory_grant` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
            ],
            reverse_sql=[
                "DROP TRIGGER IF EXISTS `cya_inventory_grant_bd`",
                "DROP TRIGGER IF EXISTS `cya_inventory_grant_bu`",
                "DROP TRIGGER IF EXISTS `cya_inventory_grant_bi`",
            ],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
