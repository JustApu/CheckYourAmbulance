"""Every deficiency table, as the old chain of 12 migrations left them (issue #720)."""

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        ("cya_accounts", "0001_initial"),
        ("cya_checklists", "0001_initial"),
        ("cya_checks", "0001_initial"),
        ("cya_core", "0001_initial"),
        ("cya_kits", "0001_initial"),
        ("cya_seals", "0001_initial"),
        ("cya_stored_files", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="DeficiencyAcknowledgementRule",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("revision", models.PositiveIntegerField()),
                ("maximum_days", models.PositiveIntegerField()),
            ],
            options={
                "db_table": "deficiency_acknowledgement_rule",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="defackrule_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"), name="defackrule_org_operation"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "revision"), name="defackrule_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="defackrule_revision_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("maximum_days__gte", 1), ("maximum_days__lte", 30)),
                        name="defackrule_max_days",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyCategory",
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "stable_category_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("revision", models.PositiveIntegerField()),
                ("label", models.CharField(max_length=200)),
                ("supply_related", models.BooleanField()),
                ("vehicle_related", models.BooleanField(default=False)),
                ("active", models.BooleanField(default=True)),
                ("effective_at", models.DateTimeField()),
            ],
            options={
                "db_table": "deficiency_category",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="defcat_org_id"),
                    models.UniqueConstraint(
                        fields=("organization", "stable_category_id", "revision"),
                        name="defcat_revision",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="defcat_revision_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("label__regex", "\\S")), name="defcat_label"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("supply_related__in", [True, False])),
                        name="defcat_bool",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("vehicle_related__in", [True, False])),
                        name="defcat_vehicle_bool",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("active__in", [True, False])), name="defcat_active_bool"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencySeverity",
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                ("code", models.CharField(db_collation="ascii_bin", max_length=30)),
                ("revision", models.PositiveIntegerField()),
                ("label", models.CharField(max_length=40)),
                ("description", models.CharField(max_length=300)),
                ("rank", models.PositiveSmallIntegerField()),
                ("active", models.BooleanField()),
                ("effective_at", models.DateTimeField()),
            ],
            options={
                "db_table": "deficiency_severity",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="defsev_org_id"),
                    models.UniqueConstraint(
                        fields=("organization", "code", "revision"), name="defsev_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="defsev_revision_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("rank__gte", 1)), name="defsev_rank_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("code__regex", "^[A-Z][A-Z0-9_]*$")), name="defsev_code"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("label__regex", "\\S")), name="defsev_label"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("description__regex", "\\S")), name="defsev_description"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("active__in", [True, False])), name="defsev_bool"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyAgeRule",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("revision", models.PositiveIntegerField()),
                ("age_thresholds_days", models.JSONField(default=list)),
                ("long_running_age_days", models.PositiveIntegerField(null=True)),
                ("long_running_extensions", models.PositiveIntegerField(null=True)),
            ],
            options={
                "db_table": "deficiency_age_rule",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="defage_org_id"),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"), name="defage_org_operation"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "revision"), name="defage_revision"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("revision__gte", 1)), name="defage_revision_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("long_running_age_days__isnull", True),
                            models.Q(
                                ("long_running_age_days__gte", 1),
                                ("long_running_age_days__lte", 3650),
                            ),
                            _connector="OR",
                        ),
                        name="defage_long_age",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("long_running_extensions__isnull", True),
                            ("long_running_extensions__gte", 1),
                            _connector="OR",
                        ),
                        name="defage_long_extensions",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="Deficiency",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("operation_ordinal", models.PositiveIntegerField(default=0)),
                ("reported_at", models.DateTimeField()),
                (
                    "reporter",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                (
                    "category_version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencycategory",
                    ),
                ),
                (
                    "severity_version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyseverity",
                    ),
                ),
                ("summary", models.CharField(max_length=200)),
                ("description", models.CharField(max_length=4000)),
                (
                    "vehicle",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehicle",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.item",
                    ),
                ),
                (
                    "kit",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.kitinstance",
                    ),
                ),
                (
                    "compartment",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.compartment",
                    ),
                ),
                (
                    "item_requirement_version",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehicleitemrequirementversion",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="deficiency_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id", "operation_ordinal"),
                        name="deficiency_org_operation",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("summary__regex", "\\S")), name="deficiency_summary"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("description__regex", "\\S")),
                        name="deficiency_description",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("compartment__isnull", True),
                            models.Q(("item__isnull", True), ("kit__isnull", True)),
                            _connector="OR",
                        ),
                        name="deficiency_one_target",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyLock",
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency_lock",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="deficiency_lock_org_id"
                    )
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyAffectedItem",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.item",
                    ),
                ),
                (
                    "definition",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.checklistitemdef",
                    ),
                ),
                (
                    "kit_definition_item",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_kits.kitdefinitionitem",
                    ),
                ),
                (
                    "kit_requirement",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_kits.vehiclekitrequirement",
                    ),
                ),
                (
                    "item_requirement_version",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehicleitemrequirementversion",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency_affected_item",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("definition__isnull", False),
                                ("kit_definition_item__isnull", True),
                                ("kit_requirement__isnull", True),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", False),
                                ("kit_requirement__isnull", True),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", True),
                                ("kit_requirement__isnull", False),
                            ),
                            _connector="OR",
                        ),
                        name="defaffect_content_source",
                    ),
                    models.UniqueConstraint(
                        fields=("deficiency", "item", "kit_definition_item"),
                        name="defaffect_kit_scope",
                    ),
                    models.UniqueConstraint(fields=("organization", "id"), name="defaffect_org_id"),
                    models.UniqueConstraint(
                        fields=("deficiency", "item", "definition"), name="defaffect_scope"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyEvent",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
                ("sequence", models.PositiveBigIntegerField()),
                (
                    "predecessor_event",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyevent",
                    ),
                ),
                ("event_type", models.CharField(max_length=30)),
                ("from_status", models.CharField(max_length=30, null=True)),
                ("to_status", models.CharField(max_length=30, null=True)),
                ("explanation", models.CharField(max_length=4000, null=True)),
                (
                    "assignee",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("deadline", models.DateTimeField(null=True)),
                ("proposed_deadline", models.DateTimeField(null=True)),
                ("follow_up_at", models.DateTimeField(null=True)),
                ("decision", models.CharField(max_length=14, null=True)),
                (
                    "request_event",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyevent",
                    ),
                ),
                ("acknowledgement_until", models.DateTimeField(null=True)),
                ("action_plan", models.CharField(max_length=4000, null=True)),
                ("suspensions_ended", models.JSONField(default=list)),
                ("correction_ref", models.CharField(max_length=4000, null=True)),
                (
                    "previous_severity_version",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyseverity",
                    ),
                ),
                (
                    "severity_version",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyseverity",
                    ),
                ),
                (
                    "verification_check",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checks.checkrecord",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency_event",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="defevent_org_id"),
                    models.UniqueConstraint(
                        fields=("deficiency", "sequence"), name="defevent_sequence"
                    ),
                    models.UniqueConstraint(
                        fields=("id", "deficiency"), name="defevent_id_deficiency"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="defevent_seq_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "REPORTED",
                                    "REPORTED_IN_ERROR",
                                    "CORRECTION_NOTICE",
                                    "REOPENED",
                                    "SEVERITY_CHANGED",
                                    "ASSIGNED",
                                    "DEADLINE_SET",
                                    "WORK_STARTED",
                                    "DEPENDENCY_ENTERED",
                                    "DEPENDENCY_REVISED",
                                    "DEPENDENCY_ENDED",
                                    "PROGRESS_NOTE",
                                    "EXTENSION_REQUESTED",
                                    "EXTENSION_DECIDED",
                                    "ESCALATION_ACKNOWLEDGED",
                                    "ADMINISTRATOR_CLOSED",
                                    "ADMINISTRATOR_REOPENED",
                                    "EMPTY_SCOPE_CLOSED",
                                    "CORRECTION_RECORDED",
                                    "VERIFICATION_CLOSED",
                                    "VERIFICATION_FAILED",
                                    "VERIFICATION_REOPENED",
                                    "SCOPE_EXPANDED",
                                    "VERIFICATION_ADDED",
                                    "CHECKS_SUSPENDED",
                                    "SUSPENSION_ENDED",
                                ),
                            )
                        ),
                        name="defevent_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("from_status__isnull", True),
                            (
                                "from_status__in",
                                (
                                    "OPEN",
                                    "IN_PROGRESS",
                                    "AWAITING_EXTERNAL_DEPENDENCY",
                                    "PENDING_VERIFICATION",
                                    "CLOSED_VERIFIED",
                                    "CLOSED_ADMINISTRATOR",
                                    "CLOSED_UNVERIFIABLE",
                                    "REPORTED_IN_ERROR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_from_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("to_status__isnull", True),
                            (
                                "to_status__in",
                                (
                                    "OPEN",
                                    "IN_PROGRESS",
                                    "AWAITING_EXTERNAL_DEPENDENCY",
                                    "PENDING_VERIFICATION",
                                    "CLOSED_VERIFIED",
                                    "CLOSED_ADMINISTRATOR",
                                    "CLOSED_UNVERIFIABLE",
                                    "REPORTED_IN_ERROR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_to_status",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("explanation__isnull", True),
                            ("explanation__regex", "\\S"),
                            _connector="OR",
                        ),
                        name="defevent_explanation",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("predecessor_event__isnull", False), ("sequence", 1), _connector="OR"
                        ),
                        name="defevent_first",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "REPORTED",
                                    "REOPENED",
                                    "CORRECTION_NOTICE",
                                    "SEVERITY_CHANGED",
                                    "ASSIGNED",
                                    "DEADLINE_SET",
                                    "WORK_STARTED",
                                    "DEPENDENCY_ENTERED",
                                    "DEPENDENCY_REVISED",
                                    "DEPENDENCY_ENDED",
                                    "PROGRESS_NOTE",
                                    "EXTENSION_REQUESTED",
                                    "EXTENSION_DECIDED",
                                    "ESCALATION_ACKNOWLEDGED",
                                    "ADMINISTRATOR_CLOSED",
                                    "ADMINISTRATOR_REOPENED",
                                    "EMPTY_SCOPE_CLOSED",
                                    "CORRECTION_RECORDED",
                                    "VERIFICATION_CLOSED",
                                    "VERIFICATION_FAILED",
                                    "VERIFICATION_REOPENED",
                                    "SCOPE_EXPANDED",
                                    "VERIFICATION_ADDED",
                                    "CHECKS_SUSPENDED",
                                    "SUSPENSION_ENDED",
                                ),
                            ),
                            models.Q(
                                ("event_type", "REPORTED_IN_ERROR"),
                                (
                                    "from_status__in",
                                    ("OPEN", "IN_PROGRESS", "PENDING_VERIFICATION"),
                                ),
                                ("to_status", "REPORTED_IN_ERROR"),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_error_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "REPORTED",
                                    "SEVERITY_CHANGED",
                                    "ASSIGNED",
                                    "DEADLINE_SET",
                                    "WORK_STARTED",
                                    "DEPENDENCY_ENTERED",
                                    "DEPENDENCY_REVISED",
                                    "DEPENDENCY_ENDED",
                                    "PROGRESS_NOTE",
                                    "EXTENSION_REQUESTED",
                                    "EXTENSION_DECIDED",
                                    "ESCALATION_ACKNOWLEDGED",
                                    "ADMINISTRATOR_CLOSED",
                                    "ADMINISTRATOR_REOPENED",
                                    "EMPTY_SCOPE_CLOSED",
                                    "CORRECTION_RECORDED",
                                    "VERIFICATION_CLOSED",
                                    "VERIFICATION_FAILED",
                                    "VERIFICATION_REOPENED",
                                    "SCOPE_EXPANDED",
                                    "VERIFICATION_ADDED",
                                    "CHECKS_SUSPENDED",
                                    "SUSPENSION_ENDED",
                                ),
                            ),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", False),
                                ("deadline__isnull", True),
                                ("explanation__isnull", False),
                                ("follow_up_at__isnull", True),
                                ("from_status__isnull", False),
                                ("proposed_deadline__isnull", True),
                                ("to_status__isnull", False),
                                models.Q(
                                    ("event_type", "REPORTED_IN_ERROR"),
                                    models.Q(
                                        ("event_type", "CORRECTION_NOTICE"),
                                        ("to_status", models.F("from_status")),
                                    ),
                                    models.Q(
                                        ("event_type", "REOPENED"),
                                        ("from_status", "REPORTED_IN_ERROR"),
                                        ("to_status", "OPEN"),
                                    ),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_effect_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("event_type", "SEVERITY_CHANGED"), _negated=True),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("deadline__isnull", True),
                                ("explanation__isnull", False),
                                ("follow_up_at__isnull", True),
                                (
                                    "from_status__in",
                                    (
                                        "OPEN",
                                        "IN_PROGRESS",
                                        "AWAITING_EXTERNAL_DEPENDENCY",
                                        "PENDING_VERIFICATION",
                                    ),
                                ),
                                ("previous_severity_version__isnull", False),
                                ("proposed_deadline__isnull", True),
                                ("severity_version__isnull", False),
                                ("to_status", models.F("from_status")),
                                ("to_status__isnull", False),
                                models.Q(
                                    ("previous_severity_version", models.F("severity_version")),
                                    _negated=True,
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_severity_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("event_type", "SEVERITY_CHANGED"),
                            models.Q(
                                ("previous_severity_version__isnull", True),
                                ("severity_version__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_severity_only_regrade",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("event_type__in", ("ASSIGNED", "DEADLINE_SET", "WORK_STARTED")),
                                _negated=True,
                            ),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("correction_ref__isnull", True),
                                ("follow_up_at__isnull", True),
                                (
                                    "from_status__in",
                                    (
                                        "OPEN",
                                        "IN_PROGRESS",
                                        "AWAITING_EXTERNAL_DEPENDENCY",
                                        "PENDING_VERIFICATION",
                                    ),
                                ),
                                ("proposed_deadline__isnull", True),
                                ("to_status__isnull", False),
                                models.Q(
                                    models.Q(
                                        ("assignee__isnull", False),
                                        ("deadline__isnull", True),
                                        ("event_type", "ASSIGNED"),
                                        ("to_status", models.F("from_status")),
                                    ),
                                    models.Q(
                                        ("assignee__isnull", True),
                                        ("deadline__isnull", False),
                                        ("event_type", "DEADLINE_SET"),
                                        ("to_status", models.F("from_status")),
                                    ),
                                    models.Q(
                                        ("assignee__isnull", True),
                                        ("deadline__isnull", True),
                                        ("event_type", "WORK_STARTED"),
                                        ("from_status", "OPEN"),
                                        ("to_status", "IN_PROGRESS"),
                                    ),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_assignment_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                (
                                    "event_type__in",
                                    (
                                        "DEPENDENCY_ENTERED",
                                        "DEPENDENCY_REVISED",
                                        "DEPENDENCY_ENDED",
                                        "PROGRESS_NOTE",
                                    ),
                                ),
                                _negated=True,
                            ),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("deadline__isnull", True),
                                ("from_status__isnull", False),
                                ("proposed_deadline__isnull", True),
                                ("to_status__isnull", False),
                                models.Q(
                                    models.Q(
                                        ("event_type", "DEPENDENCY_ENTERED"),
                                        ("explanation__isnull", False),
                                        ("from_status__in", ("OPEN", "IN_PROGRESS")),
                                        ("to_status", "AWAITING_EXTERNAL_DEPENDENCY"),
                                    ),
                                    models.Q(
                                        ("event_type", "DEPENDENCY_REVISED"),
                                        ("explanation__isnull", False),
                                        ("from_status", "AWAITING_EXTERNAL_DEPENDENCY"),
                                        ("to_status", "AWAITING_EXTERNAL_DEPENDENCY"),
                                    ),
                                    models.Q(
                                        ("event_type", "DEPENDENCY_ENDED"),
                                        ("explanation__isnull", True),
                                        ("follow_up_at__isnull", True),
                                        ("from_status", "AWAITING_EXTERNAL_DEPENDENCY"),
                                        ("to_status__in", ("OPEN", "IN_PROGRESS")),
                                    ),
                                    models.Q(
                                        ("event_type", "PROGRESS_NOTE"),
                                        ("explanation__isnull", False),
                                        ("follow_up_at__isnull", True),
                                        (
                                            "from_status__in",
                                            (
                                                "OPEN",
                                                "IN_PROGRESS",
                                                "AWAITING_EXTERNAL_DEPENDENCY",
                                                "PENDING_VERIFICATION",
                                            ),
                                        ),
                                        ("to_status", models.F("from_status")),
                                    ),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_dependency_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("event_type__in", ("EXTENSION_REQUESTED", "EXTENSION_DECIDED")),
                                _negated=True,
                            ),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("explanation__isnull", False),
                                ("follow_up_at__isnull", True),
                                (
                                    "from_status__in",
                                    (
                                        "OPEN",
                                        "IN_PROGRESS",
                                        "AWAITING_EXTERNAL_DEPENDENCY",
                                        "PENDING_VERIFICATION",
                                    ),
                                ),
                                ("to_status", models.F("from_status")),
                                models.Q(
                                    models.Q(
                                        ("deadline__isnull", True),
                                        ("decision__isnull", True),
                                        ("event_type", "EXTENSION_REQUESTED"),
                                        ("proposed_deadline__isnull", False),
                                        ("request_event__isnull", True),
                                    ),
                                    models.Q(
                                        ("decision__in", ("APPROVED", "DENIED", "DIFFERENT_DATE")),
                                        ("event_type", "EXTENSION_DECIDED"),
                                        ("proposed_deadline__isnull", True),
                                        ("request_event__isnull", False),
                                        models.Q(
                                            models.Q(
                                                ("deadline__isnull", True), ("decision", "DENIED")
                                            ),
                                            models.Q(
                                                ("deadline__isnull", False),
                                                ("decision__in", ("APPROVED", "DIFFERENT_DATE")),
                                            ),
                                            _connector="OR",
                                        ),
                                    ),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_extension_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("event_type", "EXTENSION_DECIDED"),
                            models.Q(("decision__isnull", True), ("request_event__isnull", True)),
                            _connector="OR",
                        ),
                        name="defevent_extension_only_decision",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("event_type__in", ("ESCALATION_ACKNOWLEDGED",)), _negated=True
                            ),
                            models.Q(
                                ("acknowledgement_until__isnull", False),
                                ("action_plan__isnull", False),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("deadline__isnull", True),
                                ("decision__isnull", True),
                                ("explanation__isnull", False),
                                ("follow_up_at__isnull", True),
                                (
                                    "from_status__in",
                                    (
                                        "OPEN",
                                        "IN_PROGRESS",
                                        "AWAITING_EXTERNAL_DEPENDENCY",
                                        "PENDING_VERIFICATION",
                                    ),
                                ),
                                ("previous_severity_version__isnull", True),
                                ("proposed_deadline__isnull", True),
                                ("request_event__isnull", True),
                                ("severity_version__isnull", True),
                                ("to_status", models.F("from_status")),
                                ("action_plan__regex", "\\S"),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_acknowledgement_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                (
                                    "event_type__in",
                                    (
                                        "ADMINISTRATOR_CLOSED",
                                        "ADMINISTRATOR_REOPENED",
                                        "EMPTY_SCOPE_CLOSED",
                                    ),
                                ),
                                _negated=True,
                            ),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("deadline__isnull", True),
                                ("decision__isnull", True),
                                ("explanation__isnull", False),
                                ("follow_up_at__isnull", True),
                                ("previous_severity_version__isnull", True),
                                ("proposed_deadline__isnull", True),
                                ("request_event__isnull", True),
                                ("severity_version__isnull", True),
                                ("explanation__regex", "\\S"),
                                models.Q(
                                    models.Q(
                                        ("event_type", "ADMINISTRATOR_CLOSED"),
                                        (
                                            "from_status__in",
                                            (
                                                "OPEN",
                                                "IN_PROGRESS",
                                                "AWAITING_EXTERNAL_DEPENDENCY",
                                                "PENDING_VERIFICATION",
                                            ),
                                        ),
                                        ("to_status", "CLOSED_ADMINISTRATOR"),
                                    ),
                                    models.Q(
                                        ("event_type", "EMPTY_SCOPE_CLOSED"),
                                        (
                                            "from_status__in",
                                            ("OPEN", "IN_PROGRESS", "AWAITING_EXTERNAL_DEPENDENCY"),
                                        ),
                                        ("to_status", "CLOSED_UNVERIFIABLE"),
                                    ),
                                    models.Q(
                                        ("event_type", "ADMINISTRATOR_REOPENED"),
                                        (
                                            "from_status__in",
                                            ("CLOSED_ADMINISTRATOR", "CLOSED_UNVERIFIABLE"),
                                        ),
                                        ("to_status", "OPEN"),
                                    ),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_admin_close_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("suspensions_ended", []),
                            (
                                "event_type__in",
                                (
                                    "REPORTED_IN_ERROR",
                                    "ADMINISTRATOR_CLOSED",
                                    "EMPTY_SCOPE_CLOSED",
                                    "VERIFICATION_CLOSED",
                                    "SUSPENSION_ENDED",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_suspensions_closing",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("event_type", "REPORTED"), _negated=True),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("correction_ref__isnull", True),
                                ("explanation__isnull", True),
                                ("follow_up_at__isnull", True),
                                ("from_status__isnull", True),
                                ("proposed_deadline__isnull", True),
                                ("sequence", 1),
                                ("to_status", "OPEN"),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_reported_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("event_type", "CORRECTION_RECORDED"), _negated=True),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("deadline__isnull", True),
                                ("decision__isnull", True),
                                ("explanation__isnull", True),
                                ("follow_up_at__isnull", True),
                                ("from_status", "IN_PROGRESS"),
                                ("previous_severity_version__isnull", True),
                                ("proposed_deadline__isnull", True),
                                ("request_event__isnull", True),
                                ("severity_version__isnull", True),
                                ("suspensions_ended", []),
                                ("to_status", "PENDING_VERIFICATION"),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_correction_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("event_type__in", ("VERIFICATION_CLOSED", "VERIFICATION_FAILED")),
                                _negated=True,
                            ),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("deadline__isnull", True),
                                ("decision__isnull", True),
                                ("explanation__isnull", True),
                                ("follow_up_at__isnull", True),
                                ("from_status", "PENDING_VERIFICATION"),
                                ("previous_severity_version__isnull", True),
                                ("proposed_deadline__isnull", True),
                                ("request_event__isnull", True),
                                ("severity_version__isnull", True),
                                ("verification_check__isnull", False),
                                models.Q(
                                    models.Q(
                                        ("event_type", "VERIFICATION_CLOSED"),
                                        ("to_status", "CLOSED_VERIFIED"),
                                    ),
                                    models.Q(
                                        ("event_type", "VERIFICATION_FAILED"),
                                        ("to_status", "IN_PROGRESS"),
                                    ),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_verification_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "event_type__in",
                                (
                                    "VERIFICATION_CLOSED",
                                    "VERIFICATION_FAILED",
                                    "VERIFICATION_REOPENED",
                                ),
                            ),
                            ("verification_check__isnull", True),
                            _connector="OR",
                        ),
                        name="defevent_verification_only",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("event_type__in", ("VERIFICATION_REOPENED",)), _negated=True),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("deadline__isnull", True),
                                ("decision__isnull", True),
                                ("explanation__isnull", False),
                                ("follow_up_at__isnull", True),
                                ("from_status", "CLOSED_VERIFIED"),
                                ("previous_severity_version__isnull", True),
                                ("proposed_deadline__isnull", True),
                                ("request_event__isnull", True),
                                ("severity_version__isnull", True),
                                ("suspensions_ended", []),
                                ("to_status", "OPEN"),
                                ("verification_check__isnull", False),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_verification_reopen_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("event_type__in", ("SCOPE_EXPANDED", "VERIFICATION_ADDED")),
                                _negated=True,
                            ),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("decision__isnull", True),
                                ("explanation__isnull", False),
                                ("follow_up_at__isnull", True),
                                ("previous_severity_version__isnull", True),
                                ("proposed_deadline__isnull", True),
                                ("request_event__isnull", True),
                                ("severity_version__isnull", True),
                                ("suspensions_ended", []),
                                ("verification_check__isnull", True),
                                models.Q(
                                    models.Q(
                                        ("deadline__isnull", True),
                                        ("event_type", "SCOPE_EXPANDED"),
                                        ("from_status", "PENDING_VERIFICATION"),
                                        ("to_status", "PENDING_VERIFICATION"),
                                    ),
                                    models.Q(
                                        ("deadline__isnull", False),
                                        ("event_type", "VERIFICATION_ADDED"),
                                        ("from_status", "CLOSED_VERIFIED"),
                                        ("to_status", "OPEN"),
                                    ),
                                    _connector="OR",
                                ),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_scope_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("event_type__in", ("CHECKS_SUSPENDED",)), _negated=True),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("deadline__isnull", True),
                                ("decision__isnull", True),
                                ("follow_up_at__isnull", True),
                                (
                                    "from_status__in",
                                    (
                                        "OPEN",
                                        "IN_PROGRESS",
                                        "AWAITING_EXTERNAL_DEPENDENCY",
                                        "PENDING_VERIFICATION",
                                    ),
                                ),
                                ("previous_severity_version__isnull", True),
                                ("proposed_deadline__isnull", True),
                                ("request_event__isnull", True),
                                ("severity_version__isnull", True),
                                ("suspensions_ended", []),
                                ("to_status", models.F("from_status")),
                                ("verification_check__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_suspension_shape",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("event_type__in", ("SUSPENSION_ENDED",)), _negated=True),
                            models.Q(
                                ("acknowledgement_until__isnull", True),
                                ("action_plan__isnull", True),
                                ("assignee__isnull", True),
                                ("correction_ref__isnull", True),
                                ("deadline__isnull", True),
                                ("decision__isnull", True),
                                ("follow_up_at__isnull", True),
                                (
                                    "from_status__in",
                                    (
                                        "OPEN",
                                        "IN_PROGRESS",
                                        "AWAITING_EXTERNAL_DEPENDENCY",
                                        "PENDING_VERIFICATION",
                                    ),
                                ),
                                ("previous_severity_version__isnull", True),
                                ("proposed_deadline__isnull", True),
                                ("request_event__isnull", True),
                                ("severity_version__isnull", True),
                                ("to_status", models.F("from_status")),
                                ("verification_check__isnull", True),
                                models.Q(("suspensions_ended", []), _negated=True),
                            ),
                            _connector="OR",
                        ),
                        name="defevent_suspension_end_shape",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="VerificationScopeRow",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
                (
                    "correction_event",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyevent",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.item",
                    ),
                ),
                (
                    "definition",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.checklistitemdef",
                    ),
                ),
                (
                    "kit_definition_item",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_kits.kitdefinitionitem",
                    ),
                ),
                (
                    "kit_requirement",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_kits.vehiclekitrequirement",
                    ),
                ),
                (
                    "kit_instance",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.kitinstance",
                    ),
                ),
                ("instance_key", models.CharField(db_collation="ascii_bin", max_length=36)),
                ("required_after", models.DateTimeField()),
                ("scope_revision", models.PositiveIntegerField()),
                (
                    "item_requirement_version",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehicleitemrequirementversion",
                    ),
                ),
            ],
            options={
                "db_table": "verification_scope_row",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("definition__isnull", False),
                                ("kit_definition_item__isnull", True),
                                ("kit_requirement__isnull", True),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", False),
                                ("kit_requirement__isnull", True),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", True),
                                ("kit_requirement__isnull", False),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", True),
                                ("kit_instance__isnull", False),
                                ("kit_requirement__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="verscope_content_source",
                    ),
                    models.UniqueConstraint(fields=("organization", "id"), name="verscope_org_id"),
                    models.UniqueConstraint(
                        fields=("deficiency", "scope_revision", "item", "instance_key"),
                        name="verscope_revision_item_instance",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("scope_revision__gte", 1)), name="verscope_rev_min"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "instance_key__regex",
                                "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                            )
                        ),
                        name="verscope_instance_key",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyScopeExpansion",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
                (
                    "event",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyevent",
                    ),
                ),
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.item",
                    ),
                ),
                (
                    "definition",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.checklistitemdef",
                    ),
                ),
                (
                    "kit_definition_item",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_kits.kitdefinitionitem",
                    ),
                ),
                (
                    "kit_requirement",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_kits.vehiclekitrequirement",
                    ),
                ),
                (
                    "kit_instance",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.kitinstance",
                    ),
                ),
                ("instance_key", models.CharField(db_collation="ascii_bin", max_length=36)),
                (
                    "item_requirement_version",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehicleitemrequirementversion",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency_scope_expansion",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("definition__isnull", False),
                                ("kit_definition_item__isnull", True),
                                ("kit_requirement__isnull", True),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", False),
                                ("kit_requirement__isnull", True),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", True),
                                ("kit_requirement__isnull", False),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", True),
                                ("kit_instance__isnull", False),
                                ("kit_requirement__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="defexp_content_source",
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="defexpansion_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("event", "item", "instance_key"),
                        name="defexpansion_event_item_instance",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "instance_key__regex",
                                "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                            )
                        ),
                        name="defexpansion_instance_key",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="CheckSuspension",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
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
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.item",
                    ),
                ),
                (
                    "definition",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.checklistitemdef",
                    ),
                ),
                (
                    "kit_definition_item",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_kits.kitdefinitionitem",
                    ),
                ),
                (
                    "kit_requirement",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_kits.vehiclekitrequirement",
                    ),
                ),
                (
                    "kit_instance",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.kitinstance",
                    ),
                ),
                ("instance_key", models.CharField(db_collation="ascii_bin", max_length=36)),
                ("action", models.CharField(max_length=5)),
                (
                    "deficiency_event",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyevent",
                    ),
                ),
                (
                    "prior_suspension",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.checksuspension",
                    ),
                ),
                (
                    "item_requirement_version",
                    models.ForeignKey(
                        db_constraint=False,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehicleitemrequirementversion",
                    ),
                ),
            ],
            options={
                "db_table": "check_suspension",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("definition__isnull", False),
                                ("kit_definition_item__isnull", True),
                                ("kit_requirement__isnull", True),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", False),
                                ("kit_requirement__isnull", True),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", True),
                                ("kit_requirement__isnull", False),
                            ),
                            models.Q(
                                ("definition__isnull", True),
                                ("kit_definition_item__isnull", True),
                                ("kit_instance__isnull", False),
                                ("kit_requirement__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="checksusp_content_source",
                    ),
                    models.UniqueConstraint(fields=("organization", "id"), name="checksusp_org_id"),
                    models.UniqueConstraint(
                        fields=("deficiency_event", "item", "instance_key"),
                        name="checksusp_event_item_instance",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("action", "START"), ("prior_suspension__isnull", True)),
                            models.Q(("action", "END"), ("prior_suspension__isnull", False)),
                            _connector="OR",
                        ),
                        name="checksusp_action",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "instance_key__regex",
                                "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
                            )
                        ),
                        name="checksusp_instance_key",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyEvidence",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
                (
                    "check_record",
                    models.ForeignKey(
                        db_column="check_id",
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checks.checkrecord",
                    ),
                ),
                ("note", models.CharField(max_length=4000, null=True)),
                (
                    "seal_inspection_item",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_seals.sealinspectionitem",
                    ),
                ),
                (
                    "seal_kit_count",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_seals.sealinspectionkitcount",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency_evidence",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="defevidence_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("deficiency", "check_record"), name="defevidence_check"
                    ),
                    models.UniqueConstraint(
                        fields=("deficiency", "seal_inspection_item"), name="defevidence_sealitem"
                    ),
                    models.UniqueConstraint(
                        fields=("deficiency", "seal_kit_count"), name="defevidence_sealkitcount"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("check_record__isnull", False),
                                ("note__isnull", True),
                                ("seal_inspection_item__isnull", True),
                                ("seal_kit_count__isnull", True),
                            ),
                            models.Q(
                                ("check_record__isnull", True),
                                ("note__isnull", False),
                                ("seal_inspection_item__isnull", True),
                                ("seal_kit_count__isnull", True),
                                ("note__regex", "\\S"),
                            ),
                            models.Q(
                                ("check_record__isnull", True),
                                ("note__isnull", True),
                                ("seal_inspection_item__isnull", False),
                                ("seal_kit_count__isnull", True),
                            ),
                            models.Q(
                                ("check_record__isnull", True),
                                ("note__isnull", True),
                                ("seal_inspection_item__isnull", True),
                                ("seal_kit_count__isnull", False),
                            ),
                            _connector="OR",
                        ),
                        name="defevidence_one_source",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyLink",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "lower",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
                (
                    "upper",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
                ("link_type", models.CharField(max_length=10)),
                (
                    "prior_link_event",
                    models.OneToOneField(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencylink",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency_link",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="deflink_org_id"),
                    models.CheckConstraint(
                        condition=models.Q(("lower__lt", models.F("upper"))),
                        name="deflink_canonical_order",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("link_type__in", ("ADD", "REMOVE"))),
                        name="deflink_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(("link_type", "REMOVE"), _negated=True),
                            ("prior_link_event__isnull", False),
                            _connector="OR",
                        ),
                        name="deflink_remove_has_prior",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyProjection",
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
                ("status", models.CharField(max_length=30)),
                (
                    "assignee",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("deadline", models.DateTimeField(null=True)),
                (
                    "severity_version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyseverity",
                    ),
                ),
                (
                    "last_applied_event",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyevent",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency_projection",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="defproj_org_id"),
                    models.CheckConstraint(
                        condition=models.Q(
                            (
                                "status__in",
                                (
                                    "OPEN",
                                    "IN_PROGRESS",
                                    "AWAITING_EXTERNAL_DEPENDENCY",
                                    "PENDING_VERIFICATION",
                                    "CLOSED_VERIFIED",
                                    "CLOSED_ADMINISTRATOR",
                                    "CLOSED_UNVERIFIABLE",
                                    "REPORTED_IN_ERROR",
                                ),
                            )
                        ),
                        name="defproj_status",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyPlace",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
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
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.item",
                    ),
                ),
                ("place_kind", models.CharField(max_length=12)),
                (
                    "place_slot_id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin", max_length=36, null=True
                    ),
                ),
                (
                    "compartment",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.compartment",
                    ),
                ),
                (
                    "system",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehiclesystem",
                    ),
                ),
                ("explanation", models.CharField(max_length=4000)),
            ],
            options={
                "db_table": "deficiency_place",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="defplace_org_id"),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("place_kind__in", ("COMPARTMENT", "SYSTEM", "NOT_PLACED"))
                        ),
                        name="defplace_place_kind",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            models.Q(
                                ("compartment__isnull", False),
                                ("place_kind", "COMPARTMENT"),
                                ("place_slot_id__isnull", False),
                                ("system__isnull", True),
                            ),
                            models.Q(
                                ("compartment__isnull", True),
                                ("place_kind", "SYSTEM"),
                                ("place_slot_id__isnull", False),
                                ("system__isnull", False),
                            ),
                            models.Q(
                                ("compartment__isnull", True),
                                ("place_kind", "NOT_PLACED"),
                                ("place_slot_id__isnull", True),
                                ("system__isnull", True),
                            ),
                            _connector="OR",
                        ),
                        name="defplace_place",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("explanation__regex", "\\S")),
                        name="defplace_explanation",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyRequirementMap",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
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
                (
                    "item",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.item",
                    ),
                ),
                (
                    "requirement",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehicleitemrequirement",
                    ),
                ),
                (
                    "requirement_version",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_checklists.vehicleitemrequirementversion",
                    ),
                ),
            ],
            options={
                "db_table": "deficiency_requirement_map",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="defreqmap_org_id")
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyPhoto",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "deficiency",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiency",
                    ),
                ),
                (
                    "stored_file",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_stored_files.storedfile",
                    ),
                ),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("sequence", models.PositiveBigIntegerField()),
            ],
            options={
                "db_table": "deficiency_photo",
                "constraints": [
                    models.UniqueConstraint(fields=("organization", "id"), name="defphoto_org_id"),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"), name="defphoto_org_operation"
                    ),
                    models.UniqueConstraint(
                        fields=("deficiency", "sequence"), name="defphoto_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="defphoto_seq"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="DeficiencyPhotoEvent",
            fields=[
                (
                    "command",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_core.commandreceipt",
                    ),
                ),
                ("recorded_at", models.DateTimeField()),
                ("actor_roles_at_time", models.JSONField(default=list)),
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "photo",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_deficiencies.deficiencyphoto",
                    ),
                ),
                (
                    "operation_id",
                    cya.accounts.fields.IdentityIDField(db_collation="ascii_bin", max_length=36),
                ),
                ("sequence", models.PositiveBigIntegerField()),
                ("event_type", models.CharField(max_length=10)),
                ("reason", models.CharField(max_length=4000)),
                (
                    "actor_user",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.user",
                    ),
                ),
                ("service_identity", models.CharField(blank=True, default="", max_length=200)),
                ("job_key", models.CharField(blank=True, default="", max_length=200)),
            ],
            options={
                "db_table": "deficiency_photo_event",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="defphotoevent_org_id"
                    ),
                    models.UniqueConstraint(
                        fields=("organization", "operation_id"), name="defphotoevent_org_operation"
                    ),
                    models.UniqueConstraint(fields=("photo", "sequence"), name="defphotoevent_seq"),
                    models.CheckConstraint(
                        condition=models.Q(("sequence__gte", 1)), name="defphotoevent_sequence"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("event_type__in", ("REMOVE", "PURGE"))),
                        name="defphotoevent_type",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(("reason__regex", "\\S")), name="defphotoevent_reason"
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.CreateModel(
            name="PhotoPurgeDelivery",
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
                    "organization",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_accounts.organization",
                    ),
                ),
                (
                    "outbox",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="cya_stored_files.photopurgeoutbox",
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
                ("actor_roles_at_time", models.JSONField(default=list)),
            ],
            options={
                "db_table": "photo_purge_delivery",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("organization", "id"), name="photopurgedel_org_id"
                    )
                ],
                "indexes": [],
            },
        ),
    ]
