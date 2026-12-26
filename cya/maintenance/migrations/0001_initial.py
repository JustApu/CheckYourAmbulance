"""Maintenance permission grants (SPEC 19.0.0 MAZ-1 to MAZ-3, issue #806)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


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
    ]
