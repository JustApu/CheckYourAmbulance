"""Condition values and property incidents, and the asset's condition as one of the values
(SPEC 10.13 PROP-12, OQ-110, issue #617 part A; MariaDB 11.8).

The asset's free-text ``condition`` column is replaced by a reference to a condition value. Its
old text is not carried over: the asset row triggers allow no change without an attributed
event, and each asset's history keeps the text in its event snapshots. Assets start with no
condition recorded.
"""

import importlib
import uuid

import django.db.models.deletion
from django.db import migrations, models

import cya.accounts.fields

_assets = importlib.import_module("cya.inventory.migrations.0043_property_assignment_rules")

# 0043's asset triggers name the text column this migration replaces, so they are dropped before
# it goes and 0055 writes their successors. Reversing restores them after the text column is back:
# 0055's reverse only drops its own, which MariaDB could not otherwise replace on this shape.
OLD_ASSET_TRIGGERS_DROP = [
    "DROP TRIGGER `cya_property_asset_evt_bi`",
    "DROP TRIGGER `cya_property_asset_bu`",
]
OLD_ASSET_TRIGGERS_RESTORE = [_assets.ASSET_EVENT_TRIGGER, _assets.ASSET_ROW_TRIGGER]

# (seed_key, name, name_key, sort_order), as issue #617 seeds them (PROP-12, OQ-110).
SEEDS = (
    ("GOOD", "Good", "good", 10),
    ("FAIR", "Fair", "fair", 20),
    ("DAMAGED", "Damaged", "damaged", 30),
    ("UNSERVICEABLE", "Unserviceable", "unserviceable", 40),
)


def seed_property_conditions(apps, schema_editor):
    """Give every organization the seeded condition values it lacks, matched by seed_key."""
    alias = schema_editor.connection.alias
    organization = apps.get_model("cya_accounts", "Organization")
    condition = apps.get_model("cya_inventory", "PropertyCondition")
    for organization_id in organization.objects.using(alias).values_list("pk", flat=True):
        rows = condition.objects.using(alias).filter(organization_id=organization_id)
        keys = set(rows.values_list("seed_key", flat=True))
        names = set(rows.values_list("name_key", flat=True))
        condition.objects.using(alias).bulk_create(
            condition(
                id=str(uuid.uuid4()),
                organization_id=organization_id,
                name=name,
                name_key=name_key,
                sort_order=sort_order,
                seed_key=seed_key,
            )
            for seed_key, name, name_key, sort_order in SEEDS
            if seed_key not in keys and name_key not in names
        )


def reverse_property_conditions(apps, schema_editor):
    """Remove untouched seeded values; refuse if any value was added, changed or used."""
    alias = schema_editor.connection.alias
    condition = apps.get_model("cya_inventory", "PropertyCondition")
    condition_event = apps.get_model("cya_inventory", "PropertyConditionEvent")
    defaults = {seed_key: (name, name_key, order) for seed_key, name, name_key, order in SEEDS}
    for row in condition.objects.using(alias).all():
        if row.seed_key not in defaults:
            raise RuntimeError("cannot reverse condition values after an agency added one")
        name, name_key, order = defaults[row.seed_key]
        if (
            row.name != name
            or row.name_key != name_key
            or row.sort_order != order
            or not row.active
            or row.revision != 1
            or condition_event.objects.using(alias).filter(condition_id=row.pk).exists()
        ):
            raise RuntimeError("cannot reverse condition values after a value changed")
    condition.objects.using(alias).filter(
        seed_key__in=tuple(defaults), revision=1, active=True
    ).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("cya_accounts", "0002_database_rules"),
        ("cya_core", "0005_inventory_expiry_scope"),
        ("cya_inventory", "0053_stock_hold_rules"),
    ]

    operations = [
        migrations.CreateModel(
            name="PropertyCondition",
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
                (
                    "name_key",
                    models.CharField(db_collation="utf8mb4_bin", max_length=300),
                ),
                (
                    "seed_key",
                    models.CharField(db_collation="utf8mb4_bin", max_length=16, null=True),
                ),
                ("active", models.BooleanField(default=True)),
                ("sort_order", models.PositiveIntegerField(default=0)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "property_condition",
            },
        ),
        migrations.CreateModel(
            name="PropertyConditionEvent",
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
                ("event_type", models.CharField(max_length=12)),
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_condition_event",
            },
        ),
        migrations.CreateModel(
            name="PropertyIncident",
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
                ("kind", models.CharField(max_length=11)),
                ("description", models.TextField()),
                ("reported_at", models.DateTimeField()),
                ("status", models.CharField(default="OPEN", max_length=8)),
                ("outcome", models.CharField(max_length=11, null=True)),
                ("recovered_status", models.CharField(max_length=14, null=True)),
                ("resolution_reason", models.TextField(blank=True, default="")),
                ("resolved_at", models.DateTimeField(null=True)),
                ("revision", models.PositiveIntegerField(default=1)),
            ],
            options={
                "db_table": "property_incident",
            },
        ),
        migrations.CreateModel(
            name="PropertyIncidentEvent",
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
                ("snapshot", models.JSONField()),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "property_incident_event",
            },
        ),
        migrations.RemoveConstraint(
            model_name="propertyassetevent",
            name="property_asset_evt_type",
        ),
        migrations.AddField(
            model_name="propertycondition",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddField(
            model_name="propertyassetevent",
            name="condition",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_inventory.propertycondition",
            ),
        ),
        migrations.RunSQL(sql=OLD_ASSET_TRIGGERS_DROP, reverse_sql=OLD_ASSET_TRIGGERS_RESTORE),
        migrations.RemoveField(model_name="propertyasset", name="condition"),
        migrations.AddField(
            model_name="propertyasset",
            name="condition",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_inventory.propertycondition",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyassetevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "event_type__in",
                        (
                            "CREATED",
                            "UPDATED",
                            "MOVED",
                            "CUSTODY_CHANGED",
                            "RESPONSIBILITY_CHANGED",
                            "REHOMED",
                            "ATTACHED",
                            "DETACHED",
                            "STATUS_CHANGED",
                            "COST_CORRECTED",
                            "CONDITION_CHANGED",
                        ),
                    )
                ),
                name="property_asset_evt_type",
            ),
        ),
        migrations.AddField(
            model_name="propertyconditionevent",
            name="actor_user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="propertyconditionevent",
            name="command",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_core.commandreceipt",
            ),
        ),
        migrations.AddField(
            model_name="propertyconditionevent",
            name="condition",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="events",
                to="cya_inventory.propertycondition",
            ),
        ),
        migrations.AddField(
            model_name="propertyconditionevent",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddField(
            model_name="propertyincident",
            name="asset",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="incidents",
                to="cya_inventory.propertyasset",
            ),
        ),
        migrations.AddField(
            model_name="propertyincident",
            name="assignment",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="incidents",
                to="cya_inventory.propertyassignment",
            ),
        ),
        migrations.AddField(
            model_name="propertyincident",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddField(
            model_name="propertyincident",
            name="reported_by",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="propertyincident",
            name="reported_condition",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_inventory.propertycondition",
            ),
        ),
        migrations.AddField(
            model_name="propertyincident",
            name="resolved_by",
            field=models.ForeignKey(
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="propertyincidentevent",
            name="actor_user",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.user",
            ),
        ),
        migrations.AddField(
            model_name="propertyincidentevent",
            name="command",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_core.commandreceipt",
            ),
        ),
        migrations.AddField(
            model_name="propertyincidentevent",
            name="incident",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="events",
                to="cya_inventory.propertyincident",
            ),
        ),
        migrations.AddField(
            model_name="propertyincidentevent",
            name="organization",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_accounts.organization",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertycondition",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="property_condition_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertycondition",
            constraint=models.UniqueConstraint(
                fields=("organization", "name_key"), name="property_condition_name"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertycondition",
            constraint=models.UniqueConstraint(
                fields=("organization", "seed_key"), name="property_condition_seed"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertycondition",
            constraint=models.CheckConstraint(
                condition=models.Q(("name__regex", "\\S")),
                name="property_condition_named",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertycondition",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("seed_key__isnull", True),
                    ("seed_key__in", ("GOOD", "FAIR", "DAMAGED", "UNSERVICEABLE")),
                    _connector="OR",
                ),
                name="property_condition_seed_key",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertycondition",
            constraint=models.CheckConstraint(
                condition=models.Q(("sort_order__lte", 1000000)),
                name="property_condition_sort_order",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertycondition",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__gte", 1)),
                name="property_condition_revision",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyconditionevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="property_condition_evt_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyconditionevent",
            constraint=models.UniqueConstraint(
                fields=("condition", "sequence"), name="property_condition_evt_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyconditionevent",
            constraint=models.UniqueConstraint(
                fields=("command",), name="property_condition_evt_command"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyconditionevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__gte", 1)),
                name="property_condition_evt_seq_min",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyconditionevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "event_type__in",
                        ("CREATED", "UPDATED", "DEACTIVATED", "REACTIVATED"),
                    )
                ),
                name="property_condition_evt_type",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincident",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="property_incident_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincident",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("asset__isnull", False),
                    ("assignment__isnull", False),
                    _connector="OR",
                ),
                name="property_incident_subject",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincident",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("kind__in", ("LOSS", "DAMAGE", "MALFUNCTION")),
                    models.Q(
                        ("asset__isnull", False),
                        ("kind__in", ("LOSS", "DAMAGE")),
                        _connector="OR",
                    ),
                ),
                name="property_incident_kind",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincident",
            constraint=models.CheckConstraint(
                condition=models.Q(("description__regex", "\\S")),
                name="property_incident_description",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincident",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("outcome__isnull", True),
                        ("recovered_status__isnull", True),
                        ("resolution_reason", ""),
                        ("resolved_at__isnull", True),
                        ("resolved_by__isnull", True),
                        ("status", "OPEN"),
                    ),
                    models.Q(
                        (
                            "outcome__in",
                            (
                                "AVAILABLE",
                                "UNAVAILABLE",
                                "RECOVERED",
                                "RETIRED",
                                "WRITTEN_OFF",
                                "RECORDED",
                            ),
                        ),
                        ("resolved_at__isnull", False),
                        ("resolved_by__isnull", False),
                        ("status", "RESOLVED"),
                    ),
                    _connector="OR",
                ),
                name="property_incident_resolution",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincident",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("outcome", "RECOVERED"),
                        ("recovered_status__in", ("IN_SERVICE", "OUT_OF_SERVICE")),
                    ),
                    models.Q(
                        models.Q(("outcome", "RECOVERED"), _negated=True),
                        ("recovered_status__isnull", True),
                    ),
                    ("outcome__isnull", True),
                    _connector="OR",
                ),
                name="property_incident_recovered",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincident",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("outcome__isnull", True),
                    models.Q(
                        ("outcome__in", ("RETIRED", "WRITTEN_OFF", "RECORDED")),
                        _negated=True,
                    ),
                    ("resolution_reason__regex", "\\S"),
                    _connector="OR",
                ),
                name="property_incident_reason",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincident",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("outcome__isnull", True),
                    models.Q(("outcome", "RECOVERED"), _negated=True),
                    ("kind", "LOSS"),
                    _connector="OR",
                ),
                name="property_incident_recovery_loss",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincident",
            constraint=models.CheckConstraint(
                condition=models.Q(("revision__in", (1, 2))),
                name="property_incident_revision",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentevent",
            constraint=models.UniqueConstraint(
                fields=("organization", "id"), name="property_incident_evt_org_id"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentevent",
            constraint=models.UniqueConstraint(
                fields=("incident", "sequence"), name="property_incident_evt_sequence"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentevent",
            constraint=models.UniqueConstraint(
                fields=("command",), name="property_incident_evt_command"
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentevent",
            constraint=models.CheckConstraint(
                condition=models.Q(("sequence__in", (1, 2))),
                name="property_incident_evt_seq",
            ),
        ),
        migrations.AddConstraint(
            model_name="propertyincidentevent",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(("event_type", "REPORTED"), ("sequence", 1)),
                    models.Q(("event_type", "RESOLVED"), ("sequence", 2)),
                    _connector="OR",
                ),
                name="property_incident_evt_type",
            ),
        ),
        migrations.RunPython(seed_property_conditions, reverse_property_conditions),
    ]
