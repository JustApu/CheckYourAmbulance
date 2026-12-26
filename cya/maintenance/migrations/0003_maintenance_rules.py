"""Maintenance templates, rules and margins (SPEC 19.0.0 MRL-1 to MRL-8, issue #807)."""

import datetime

import django.db.models.deletion
import django.db.models.expressions
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_checklists", "0004_vehicle_officer_roles"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_maintenance", "0002_database_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="MaintenanceRule",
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
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                    "vehicle",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehicle",
                    ),
                ),
            ],
            options={
                "db_table": "maintenance_rule",
            },
        ),
        migrations.CreateModel(
            name="MaintenanceSetting",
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
                ("revision", models.PositiveIntegerField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
                ("module", models.CharField(max_length=32)),
                ("time_margin_days", models.PositiveIntegerField()),
                ("margin_mi", models.DecimalField(decimal_places=1, max_digits=10, null=True)),
                ("margin_km", models.DecimalField(decimal_places=1, max_digits=10, null=True)),
                ("margin_hours", models.DecimalField(decimal_places=1, max_digits=10, null=True)),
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
                        related_name="+",
                        to="cya_core.commandreceipt",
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
            ],
            options={
                "db_table": "maintenance_setting",
            },
        ),
        migrations.CreateModel(
            name="MaintenanceTemplate",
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
                ("revision", models.PositiveIntegerField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
                ("name", models.CharField(max_length=120)),
                ("instructions", models.CharField(default="", max_length=4000)),
                ("time_amount", models.PositiveIntegerField(null=True)),
                ("time_unit", models.CharField(max_length=6, null=True)),
                ("time_margin_days", models.PositiveIntegerField(null=True)),
                (
                    "distance_amount",
                    models.DecimalField(decimal_places=1, max_digits=10, null=True),
                ),
                ("distance_unit", models.CharField(max_length=2, null=True)),
                (
                    "distance_margin",
                    models.DecimalField(decimal_places=1, max_digits=10, null=True),
                ),
                ("hours_amount", models.DecimalField(decimal_places=1, max_digits=10, null=True)),
                ("hours_margin", models.DecimalField(decimal_places=1, max_digits=10, null=True)),
                ("fixed_calendar", models.BooleanField(default=False)),
                ("active", models.BooleanField(default=True)),
                ("reason", models.CharField(max_length=4000, null=True)),
                (
                    "template_key",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("module", models.CharField(max_length=32)),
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
                        related_name="+",
                        to="cya_core.commandreceipt",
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
            ],
            options={
                "db_table": "maintenance_template",
            },
        ),
        migrations.CreateModel(
            name="MaintenanceRuleVersion",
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
                ("revision", models.PositiveIntegerField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
                ("actor_custom_roles_at_time", models.JSONField(default=list)),
                ("recorded_at", models.DateTimeField()),
                ("name", models.CharField(max_length=120)),
                ("instructions", models.CharField(default="", max_length=4000)),
                ("time_amount", models.PositiveIntegerField(null=True)),
                ("time_unit", models.CharField(max_length=6, null=True)),
                ("time_margin_days", models.PositiveIntegerField(null=True)),
                (
                    "distance_amount",
                    models.DecimalField(decimal_places=1, max_digits=10, null=True),
                ),
                ("distance_unit", models.CharField(max_length=2, null=True)),
                (
                    "distance_margin",
                    models.DecimalField(decimal_places=1, max_digits=10, null=True),
                ),
                ("hours_amount", models.DecimalField(decimal_places=1, max_digits=10, null=True)),
                ("hours_margin", models.DecimalField(decimal_places=1, max_digits=10, null=True)),
                ("fixed_calendar", models.BooleanField(default=False)),
                ("active", models.BooleanField(default=True)),
                ("reason", models.CharField(max_length=4000, null=True)),
                ("event", models.CharField(max_length=9)),
                ("start_on", models.DateField()),
                ("start_odometer", models.DecimalField(decimal_places=1, max_digits=10, null=True)),
                ("start_odometer_unit", models.CharField(max_length=2, null=True)),
                ("start_hours", models.DecimalField(decimal_places=1, max_digits=10, null=True)),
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
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                    "rule",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="versions",
                        to="cya_maintenance.maintenancerule",
                    ),
                ),
                (
                    "source_template",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_maintenance.maintenancetemplate",
                    ),
                ),
            ],
            options={
                "db_table": "maintenance_rule_version",
            },
        ),
        migrations.AddConstraint(
            model_name="maintenancerule",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="maint_rule_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancesetting",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="maint_set_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancesetting",
            constraint=models.UniqueConstraint(
                fields=("organization", "module", "revision"), name="maint_set_module_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancesetting",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="maint_set_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancesetting",
            constraint=models.CheckConstraint(
                condition=models.Q(("time_margin_days__lte", 36500)), name="maint_set_days"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancesetting",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("margin_hours__gte", 0),
                        ("margin_hours__lt", 10000000),
                        ("margin_km__gte", 0),
                        ("margin_km__lt", 10000000),
                        ("margin_mi__gte", 0),
                        ("margin_mi__lt", 10000000),
                        ("module", "vehicle_maintenance"),
                    ),
                    models.Q(
                        ("margin_hours__isnull", True),
                        ("margin_km__isnull", True),
                        ("margin_mi__isnull", True),
                        ("module", "equipment_maintenance"),
                    ),
                    _connector="OR",
                ),
                name="maint_set_margins",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="maint_tpl_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="maint_tpl_name"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("reason__isnull", True), ("reason__regex", "\\S"), _connector="OR"
                ),
                name="maint_tpl_reason",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="maint_tpl_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("time_amount__isnull", False),
                    ("distance_amount__isnull", False),
                    ("hours_amount__isnull", False),
                    _connector="OR",
                ),
                name="maint_tpl_interval",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("time_amount__isnull", True), ("time_unit__isnull", True)),
                    models.Q(
                        ("time_amount__gte", 1), ("time_amount__lte", 36500), ("time_unit", "days")
                    ),
                    models.Q(
                        ("time_amount__gte", 1), ("time_amount__lte", 5200), ("time_unit", "weeks")
                    ),
                    models.Q(
                        ("time_amount__gte", 1), ("time_amount__lte", 1200), ("time_unit", "months")
                    ),
                    models.Q(
                        ("time_amount__gte", 1), ("time_amount__lte", 100), ("time_unit", "years")
                    ),
                    _connector="OR",
                ),
                name="maint_tpl_time",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("time_margin_days__isnull", True),
                    models.Q(
                        (
                            "time_margin_days__lt",
                            django.db.models.expressions.CombinedExpression(
                                models.F("time_amount"), "*", models.Value(1)
                            ),
                        ),
                        ("time_unit", "days"),
                    ),
                    models.Q(
                        (
                            "time_margin_days__lt",
                            django.db.models.expressions.CombinedExpression(
                                models.F("time_amount"), "*", models.Value(7)
                            ),
                        ),
                        ("time_unit", "weeks"),
                    ),
                    models.Q(
                        (
                            "time_margin_days__lt",
                            django.db.models.expressions.CombinedExpression(
                                models.F("time_amount"), "*", models.Value(31)
                            ),
                        ),
                        ("time_unit", "months"),
                    ),
                    models.Q(
                        (
                            "time_margin_days__lt",
                            django.db.models.expressions.CombinedExpression(
                                models.F("time_amount"), "*", models.Value(366)
                            ),
                        ),
                        ("time_unit", "years"),
                    ),
                    _connector="OR",
                ),
                name="maint_tpl_time_margin",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("distance_amount__isnull", True), ("distance_unit__isnull", True)),
                    models.Q(
                        ("distance_amount__isnull", False), ("distance_unit__in", ("mi", "km"))
                    ),
                    _connector="OR",
                ),
                name="maint_tpl_distance_unit",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("distance_amount__isnull", True), ("distance_margin__isnull", True)),
                    models.Q(
                        ("distance_amount__gt", 0),
                        ("distance_amount__lt", 10000000),
                        models.Q(
                            ("distance_margin__isnull", True),
                            models.Q(
                                ("distance_margin__gte", 0),
                                ("distance_margin__lt", models.F("distance_amount")),
                            ),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="maint_tpl_distance",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("hours_amount__isnull", True), ("hours_margin__isnull", True)),
                    models.Q(
                        ("hours_amount__gt", 0),
                        ("hours_amount__lt", 10000000),
                        models.Q(
                            ("hours_margin__isnull", True),
                            models.Q(
                                ("hours_margin__gte", 0),
                                ("hours_margin__lt", models.F("hours_amount")),
                            ),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="maint_tpl_hours",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("fixed_calendar", False), ("time_amount__isnull", False), _connector="OR"
                ),
                name="maint_tpl_fixed",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.UniqueConstraint(
                fields=("organization", "template_key", "revision"), name="maint_tpl_key_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("module__in", ("vehicle_maintenance", "equipment_maintenance"))
                ),
                name="maint_tpl_module",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenancetemplate",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("module", "vehicle_maintenance"),
                    models.Q(("distance_amount__isnull", True), ("hours_amount__isnull", True)),
                    _connector="OR",
                ),
                name="maint_tpl_equipment_time",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="maint_rule_v_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")), name="maint_rule_v_name"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("reason__isnull", True), ("reason__regex", "\\S"), _connector="OR"
                ),
                name="maint_rule_v_reason",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)), name="maint_rule_v_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("time_amount__isnull", False),
                    ("distance_amount__isnull", False),
                    ("hours_amount__isnull", False),
                    _connector="OR",
                ),
                name="maint_rule_v_interval",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("time_amount__isnull", True), ("time_unit__isnull", True)),
                    models.Q(
                        ("time_amount__gte", 1), ("time_amount__lte", 36500), ("time_unit", "days")
                    ),
                    models.Q(
                        ("time_amount__gte", 1), ("time_amount__lte", 5200), ("time_unit", "weeks")
                    ),
                    models.Q(
                        ("time_amount__gte", 1), ("time_amount__lte", 1200), ("time_unit", "months")
                    ),
                    models.Q(
                        ("time_amount__gte", 1), ("time_amount__lte", 100), ("time_unit", "years")
                    ),
                    _connector="OR",
                ),
                name="maint_rule_v_time",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("time_margin_days__isnull", True),
                    models.Q(
                        (
                            "time_margin_days__lt",
                            django.db.models.expressions.CombinedExpression(
                                models.F("time_amount"), "*", models.Value(1)
                            ),
                        ),
                        ("time_unit", "days"),
                    ),
                    models.Q(
                        (
                            "time_margin_days__lt",
                            django.db.models.expressions.CombinedExpression(
                                models.F("time_amount"), "*", models.Value(7)
                            ),
                        ),
                        ("time_unit", "weeks"),
                    ),
                    models.Q(
                        (
                            "time_margin_days__lt",
                            django.db.models.expressions.CombinedExpression(
                                models.F("time_amount"), "*", models.Value(31)
                            ),
                        ),
                        ("time_unit", "months"),
                    ),
                    models.Q(
                        (
                            "time_margin_days__lt",
                            django.db.models.expressions.CombinedExpression(
                                models.F("time_amount"), "*", models.Value(366)
                            ),
                        ),
                        ("time_unit", "years"),
                    ),
                    _connector="OR",
                ),
                name="maint_rule_v_time_margin",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("distance_amount__isnull", True), ("distance_unit__isnull", True)),
                    models.Q(
                        ("distance_amount__isnull", False), ("distance_unit__in", ("mi", "km"))
                    ),
                    _connector="OR",
                ),
                name="maint_rule_v_distance_unit",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("distance_amount__isnull", True), ("distance_margin__isnull", True)),
                    models.Q(
                        ("distance_amount__gt", 0),
                        ("distance_amount__lt", 10000000),
                        models.Q(
                            ("distance_margin__isnull", True),
                            models.Q(
                                ("distance_margin__gte", 0),
                                ("distance_margin__lt", models.F("distance_amount")),
                            ),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="maint_rule_v_distance",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("hours_amount__isnull", True), ("hours_margin__isnull", True)),
                    models.Q(
                        ("hours_amount__gt", 0),
                        ("hours_amount__lt", 10000000),
                        models.Q(
                            ("hours_margin__isnull", True),
                            models.Q(
                                ("hours_margin__gte", 0),
                                ("hours_margin__lt", models.F("hours_amount")),
                            ),
                            _connector="OR",
                        ),
                    ),
                    _connector="OR",
                ),
                name="maint_rule_v_hours",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("fixed_calendar", False), ("time_amount__isnull", False), _connector="OR"
                ),
                name="maint_rule_v_fixed",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.UniqueConstraint(
                fields=("organization", "rule", "revision"), name="maint_rule_v_rule_revision"
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("active", True), ("event", "CREATED"), ("revision", 1)),
                    models.Q(
                        ("active", True),
                        ("event__in", ("CHANGED", "RESTARTED")),
                        ("revision__gt", 1),
                    ),
                    models.Q(
                        ("active", False),
                        ("event", "ENDED"),
                        ("reason__isnull", False),
                        ("revision__gt", 1),
                    ),
                    _connector="OR",
                ),
                name="maint_rule_v_event",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("start_on__gte", datetime.date(1900, 1, 1)),
                    ("start_on__lte", datetime.date(2199, 12, 31)),
                ),
                name="maint_rule_v_start_on",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("start_odometer__isnull", True), ("start_odometer_unit__isnull", True)
                    ),
                    models.Q(
                        ("start_odometer__gte", 0),
                        ("start_odometer__lt", 10000000),
                        ("start_odometer_unit__in", ("mi", "km")),
                    ),
                    _connector="OR",
                ),
                name="maint_rule_v_start_odo",
            ),
        ),
        migrations.AddConstraint(
            model_name="maintenanceruleversion",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("start_hours__isnull", True),
                    models.Q(("start_hours__gte", 0), ("start_hours__lt", 10000000)),
                    _connector="OR",
                ),
                name="maint_rule_v_start_hours",
            ),
        ),
    ]
