"""Custom Inventory role identities and receipt-linked membership history (SPEC 3.1a, issue #579)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


def refuse_reverse_with_rows(apps, schema_editor):
    """Retain role and membership history; refuse reversal after any row is written."""
    alias = schema_editor.connection.alias
    for name in ("CustomRole", "CustomRoleEvent", "CustomRoleAssignment"):
        model = apps.get_model("cya_authorization", name)
        if model._default_manager.using(alias).exists():
            raise RuntimeError(
                f"cannot reverse custom roles while {model._meta.db_table} holds rows; "
                "restore a backup or rebuild the database instead"
            )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_authorization", "0003_vehicle_officer_roles"),
        ("cya_core", "0003_vehicle_officer_roles"),
    ]

    operations = [
        migrations.CreateModel(
            name="CustomRole",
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
                ("name", models.CharField(max_length=100)),
                ("active", models.BooleanField(default=True)),
                ("revision", models.PositiveBigIntegerField(default=1)),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "custom_role",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="custom_role_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "name"), name="custom_role_name"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", r"\S")), name="custom_role_name_nonblank"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="custom_role_revision"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="CustomRoleEvent",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=8)),
                ("name", models.CharField(max_length=100)),
                ("active", models.BooleanField()),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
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
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="events",
                        to="cya_authorization.customrole",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "custom_role_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="custom_role_evt_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("custom_role", "sequence"), name="custom_role_evt_seq"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="custom_role_evt_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("event_type__in", ["CREATED", "RENAMED", "RETIRED"])),
                        name="custom_role_evt_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("name__regex", r"\S")), name="custom_role_evt_name"
                    ),
                ],
            },
        ),
        migrations.CreateModel(
            name="CustomRoleAssignment",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("sequence", models.PositiveBigIntegerField()),
                ("action", models.CharField(max_length=6)),
                ("recorded_at", models.DateTimeField()),
                (
                    "actor_user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="custom_role_changes",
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
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="assignments",
                        to="cya_authorization.customrole",
                    ),
                ),
                (
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "prior_grant",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_authorization.customroleassignment",
                    ),
                ),
                (
                    "user",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="custom_role_events",
                        to="cya_accounts.user",
                    ),
                ),
            ],
            options={
                "db_table": "custom_role_assignment",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="custom_assign_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("user", "custom_role", "sequence"), name="custom_assign_seq"
                    ),
                    models.UniqueConstraint(
                        fields=("prior_grant",), name="custom_assign_one_revoke"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="custom_assign_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("action", "GRANT"), ("prior_grant__isnull", True)),
                            models.Q(("action", "REVOKE"), ("prior_grant__isnull", False)),
                            _connector="OR",
                        ),
                        name="custom_assign_action_prior",
                    ),
                ],
            },
        ),
        migrations.RunSQL(
            sql=[
                "ALTER TABLE `custom_role_event` ADD CONSTRAINT `custom_role_evt_role_org_fk` FOREIGN KEY (organization_id,custom_role_id) REFERENCES `custom_role` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `custom_role_event` ADD CONSTRAINT `custom_role_evt_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `custom_role_event` ADD CONSTRAINT `custom_role_evt_command_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `custom_role_assignment` ADD CONSTRAINT `custom_assign_role_org_fk` FOREIGN KEY (organization_id,custom_role_id) REFERENCES `custom_role` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `custom_role_assignment` ADD CONSTRAINT `custom_assign_user_org_fk` FOREIGN KEY (organization_id,user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `custom_role_assignment` ADD CONSTRAINT `custom_assign_actor_org_fk` FOREIGN KEY (organization_id,actor_user_id) REFERENCES `user` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `custom_role_assignment` ADD CONSTRAINT `custom_assign_command_org_fk` FOREIGN KEY (organization_id,command_id) REFERENCES `command_receipt` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
                "ALTER TABLE `custom_role_assignment` ADD CONSTRAINT `custom_assign_prior_org_fk` FOREIGN KEY (organization_id,prior_grant_id) REFERENCES `custom_role_assignment` (organization_id,id) ON DELETE RESTRICT ON UPDATE RESTRICT",
            ],
            reverse_sql=[
                "ALTER TABLE `custom_role_assignment` DROP FOREIGN KEY `custom_assign_prior_org_fk`",
                "ALTER TABLE `custom_role_assignment` DROP FOREIGN KEY `custom_assign_command_org_fk`",
                "ALTER TABLE `custom_role_assignment` DROP FOREIGN KEY `custom_assign_actor_org_fk`",
                "ALTER TABLE `custom_role_assignment` DROP FOREIGN KEY `custom_assign_user_org_fk`",
                "ALTER TABLE `custom_role_assignment` DROP FOREIGN KEY `custom_assign_role_org_fk`",
                "ALTER TABLE `custom_role_event` DROP FOREIGN KEY `custom_role_evt_command_org_fk`",
                "ALTER TABLE `custom_role_event` DROP FOREIGN KEY `custom_role_evt_actor_org_fk`",
                "ALTER TABLE `custom_role_event` DROP FOREIGN KEY `custom_role_evt_role_org_fk`",
            ],
        ),
        migrations.RunSQL(
            sql=[
                "ALTER TABLE `custom_role` ADD CONSTRAINT `cya_custom_role_uuid` CHECK (cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')",
                "ALTER TABLE `custom_role_event` ADD CONSTRAINT `cya_custom_role_evt_uuid` CHECK (cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')",
                "ALTER TABLE `custom_role_assignment` ADD CONSTRAINT `cya_custom_assign_uuid` CHECK (cast(`id` as char charset binary) regexp '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')",
                'ALTER TABLE `custom_role_event` ADD CONSTRAINT `cya_custom_role_evt_roles` CHECK (json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))',
                'ALTER TABLE `custom_role_assignment` ADD CONSTRAINT `cya_custom_assign_roles` CHECK (json_type(`actor_roles_at_time`) = \'ARRAY\' and json_length(`actor_roles_at_time`) <= 6 and json_contains(\'["CREW","EMT","SUPERVISOR","SUPPLY_OFFICER","VEHICLE_OFFICER","ADMINISTRATOR"]\',`actor_roles_at_time`))',
                "ALTER TABLE `custom_role_event` ADD CONSTRAINT `cya_custom_role_evt_custom_roles` CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
                "ALTER TABLE `custom_role_assignment` ADD CONSTRAINT `cya_custom_assign_custom_roles` CHECK (json_type(`actor_custom_roles_at_time`) = 'ARRAY')",
            ],
            reverse_sql=[
                "ALTER TABLE `custom_role_assignment` DROP CONSTRAINT `cya_custom_assign_roles`",
                "ALTER TABLE `custom_role_assignment` DROP CONSTRAINT `cya_custom_assign_custom_roles`",
                "ALTER TABLE `custom_role_event` DROP CONSTRAINT `cya_custom_role_evt_custom_roles`",
                "ALTER TABLE `custom_role_event` DROP CONSTRAINT `cya_custom_role_evt_roles`",
                "ALTER TABLE `custom_role_assignment` DROP CONSTRAINT `cya_custom_assign_uuid`",
                "ALTER TABLE `custom_role_event` DROP CONSTRAINT `cya_custom_role_evt_uuid`",
                "ALTER TABLE `custom_role` DROP CONSTRAINT `cya_custom_role_uuid`",
            ],
        ),
        migrations.RunSQL(
            sql=[
                "CREATE TRIGGER `cya_custom_role_bi` BEFORE INSERT ON `custom_role` FOR EACH ROW BEGIN IF NEW.revision<>1 OR NEW.active<>1 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role must start at revision one and active'; END IF; IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.organization_id=NEW.organization_id AND r.command_type='CUSTOM_ROLE_CREATE' AND r.actor_user_id IS NOT NULL AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.custom_role_id'))=NEW.id AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.name'))=NEW.name AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.active'))='true' AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.revision'))=NEW.revision) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role creation receipt mismatch'; END IF; END",
                "CREATE TRIGGER `cya_custom_role_delete` BEFORE DELETE ON `custom_role` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom roles are retained'",
                "CREATE TRIGGER `cya_custom_role_bu` BEFORE UPDATE ON `custom_role` FOR EACH ROW BEGIN IF NOT (BINARY OLD.id <=> BINARY NEW.id) OR OLD.organization_id <> NEW.organization_id THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'immutable header fields'; END IF; IF OLD.active<>1 OR NEW.revision<>OLD.revision+1 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role revision mismatch'; END IF; IF NOT EXISTS (SELECT 1 FROM custom_role_event e JOIN command_receipt r ON r.id=e.command_id AND r.organization_id=e.organization_id WHERE e.custom_role_id=OLD.id AND e.organization_id=OLD.organization_id AND e.sequence=NEW.revision AND e.name=NEW.name AND e.active=NEW.active AND e.event_type IN ('RENAMED','RETIRED') AND r.command_type=IF(e.event_type='RENAMED','CUSTOM_ROLE_RENAME','CUSTOM_ROLE_RETIRE')) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role update has no matching event'; END IF; END",
                "CREATE TRIGGER `cya_custom_role_event_bi` BEFORE INSERT ON `custom_role_event` FOR EACH ROW BEGIN DECLARE current_revision BIGINT; SELECT revision INTO current_revision FROM custom_role WHERE id=NEW.custom_role_id AND organization_id=NEW.organization_id; IF NEW.sequence <> (SELECT COALESCE(MAX(e.sequence),0)+1 FROM custom_role_event e WHERE e.custom_role_id=NEW.custom_role_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role sequence mismatch'; END IF; IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type=CASE NEW.event_type WHEN 'CREATED' THEN 'CUSTOM_ROLE_CREATE' WHEN 'RENAMED' THEN 'CUSTOM_ROLE_RENAME' WHEN 'RETIRED' THEN 'CUSTOM_ROLE_RETIRE' END AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.custom_role_id'))=NEW.custom_role_id AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.name'))=NEW.name AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.active'))=IF(NEW.active,'true','false') AND JSON_UNQUOTE(JSON_EXTRACT(r.response_body,'$.revision'))=NEW.sequence) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role event receipt mismatch'; END IF; IF NEW.event_type='CREATED' AND NOT EXISTS (SELECT 1 FROM custom_role c WHERE c.id=NEW.custom_role_id AND c.organization_id=NEW.organization_id AND c.name=NEW.name AND c.active=NEW.active AND c.revision=NEW.sequence) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role creation snapshot mismatch'; END IF; IF NEW.event_type IN ('RENAMED','RETIRED') AND (current_revision+1<>NEW.sequence OR NOT EXISTS (SELECT 1 FROM custom_role c WHERE c.id=NEW.custom_role_id AND c.organization_id=NEW.organization_id AND c.active=1)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role event revision mismatch'; END IF; END",
                "CREATE TRIGGER `cya_custom_role_event_bu` BEFORE UPDATE ON `custom_role_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
                "CREATE TRIGGER `cya_custom_role_event_bd` BEFORE DELETE ON `custom_role_event` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
                "CREATE TRIGGER `cya_custom_assign_bi` BEFORE INSERT ON `custom_role_assignment` FOR EACH ROW BEGIN IF NEW.sequence <> (SELECT COALESCE(MAX(a.sequence),0)+1 FROM custom_role_assignment a WHERE a.custom_role_id=NEW.custom_role_id AND a.user_id=NEW.user_id) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role assignment sequence mismatch'; END IF; IF NOT EXISTS (SELECT 1 FROM command_receipt r WHERE r.id=NEW.command_id AND r.organization_id=NEW.organization_id AND r.actor_user_id=NEW.actor_user_id AND r.recorded_at=NEW.recorded_at AND r.command_type IN ('CUSTOM_ROLE_ASSIGN','CUSTOM_ROLE_REVOKE')) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role assignment receipt attribution mismatch'; END IF; IF NEW.action='REVOKE' AND NOT EXISTS (SELECT 1 FROM custom_role_assignment a WHERE a.id=NEW.prior_grant_id AND a.organization_id=NEW.organization_id AND a.custom_role_id=NEW.custom_role_id AND a.user_id=NEW.user_id AND a.action='GRANT') THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role revocation mismatch'; END IF; IF NEW.action='GRANT' AND EXISTS (SELECT 1 FROM custom_role_assignment a WHERE a.custom_role_id=NEW.custom_role_id AND a.user_id=NEW.user_id AND a.action='GRANT' AND NOT EXISTS (SELECT 1 FROM custom_role_assignment x WHERE x.prior_grant_id=a.id)) THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'custom role already assigned'; END IF; END",
                "CREATE TRIGGER `cya_custom_assign_bu` BEFORE UPDATE ON `custom_role_assignment` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
                "CREATE TRIGGER `cya_custom_assign_bd` BEFORE DELETE ON `custom_role_assignment` FOR EACH ROW SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'append-only table'",
            ],
            reverse_sql=[
                "DROP TRIGGER IF EXISTS `cya_custom_assign_bd`",
                "DROP TRIGGER IF EXISTS `cya_custom_assign_bu`",
                "DROP TRIGGER IF EXISTS `cya_custom_assign_bi`",
                "DROP TRIGGER IF EXISTS `cya_custom_role_event_bd`",
                "DROP TRIGGER IF EXISTS `cya_custom_role_event_bu`",
                "DROP TRIGGER IF EXISTS `cya_custom_role_event_bi`",
                "DROP TRIGGER IF EXISTS `cya_custom_role_bu`",
                "DROP TRIGGER IF EXISTS `cya_custom_role_delete`",
                "DROP TRIGGER IF EXISTS `cya_custom_role_bi`",
            ],
        ),
        migrations.RunPython(migrations.RunPython.noop, refuse_reverse_with_rows),
    ]
