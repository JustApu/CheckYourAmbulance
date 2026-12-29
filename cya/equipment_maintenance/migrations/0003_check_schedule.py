"""The schedule revisions of equipment checklists (SPEC §11.12 EQC-8, issue #834)."""

import datetime

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0006_maintenance_expiry_scopes"),
        ("cya_equipment_maintenance", "0002_database_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="EquipmentCheckSchedule",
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
                (
                    "checklist_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                (
                    "asset_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("revision", models.PositiveIntegerField()),
                (
                    "prior_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                ("event", models.CharField(max_length=10)),
                ("repeat", models.CharField(max_length=20, null=True)),
                ("weekdays", models.PositiveSmallIntegerField(null=True)),
                ("every", models.PositiveIntegerField(null=True)),
                ("first_date", models.DateField(null=True)),
                ("due_time", models.TimeField(null=True)),
                ("window_seconds", models.PositiveIntegerField(null=True)),
                ("grace_seconds", models.PositiveIntegerField(null=True)),
                ("zone", models.CharField(max_length=100, null=True)),
                ("effective_at", models.DateTimeField()),
                ("reason", models.CharField(max_length=2000, null=True)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        to="cya_accounts.organization",
                    ),
                ),
            ],
            options={
                "db_table": "equipment_check_schedule",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "checklist_id", "revision"),
                        name="eq_sch_revision",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "id", "asset_id"),
                        name="eq_sch_asset_pin",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "id", "checklist_id"),
                        name="eq_sch_checklist_pin",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("event", "SET"),
                                ("prior_id__isnull", True),
                                ("revision", 1),
                            ),
                            models.Q(("prior_id__isnull", False), ("revision__gt", 1)),
                            _connector="OR",
                        ),
                        name="eq_sch_order",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("effective_at__gte", models.F("recorded_at"))),
                        name="eq_sch_effective",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("due_time__isnull", False),
                                ("event", "SET"),
                                ("first_date__isnull", False),
                                ("grace_seconds__isnull", False),
                                ("reason__isnull", True),
                                ("repeat__isnull", False),
                                ("window_seconds__isnull", False),
                                ("zone__isnull", False),
                                models.Q(
                                    models.Q(
                                        ("every__isnull", True),
                                        ("repeat", "daily"),
                                        ("weekdays__isnull", True),
                                    ),
                                    models.Q(
                                        ("every__isnull", True),
                                        ("repeat", "days_of_week"),
                                        ("weekdays__gte", 1),
                                        ("weekdays__isnull", False),
                                        ("weekdays__lte", 127),
                                    ),
                                    models.Q(
                                        ("every__gte", 1),
                                        ("every__isnull", False),
                                        ("every__lte", 36500),
                                        ("repeat", "days"),
                                        ("weekdays__isnull", True),
                                    ),
                                    models.Q(
                                        ("every__gte", 1),
                                        ("every__isnull", False),
                                        ("every__lte", 1200),
                                        ("repeat", "months"),
                                        ("weekdays__isnull", True),
                                    ),
                                    _connector="OR",
                                ),
                                ("first_date__gte", datetime.date(1900, 1, 1)),
                                ("first_date__lte", datetime.date(2199, 12, 31)),
                                ("grace_seconds__lte", 2147483647),
                                ("window_seconds__lte", 2147483647),
                            ),
                            models.Q(
                                ("due_time__isnull", True),
                                ("event", "ENDED"),
                                ("every__isnull", True),
                                ("first_date__isnull", True),
                                ("grace_seconds__isnull", True),
                                ("reason__isnull", False),
                                ("repeat__isnull", True),
                                ("weekdays__isnull", True),
                                ("window_seconds__isnull", True),
                                ("zone__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="eq_sch_fields",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("reason__isnull", True),
                            ("reason__regex", "\\S"),
                            _connector="OR",
                        ),
                        name="eq_sch_reason",
                    ),
                ],
            },
        ),
    ]
