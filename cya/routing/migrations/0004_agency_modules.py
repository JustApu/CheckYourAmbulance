"""Agency modules (SPEC 16.0.0 TEN-7, issue #541).

- routing_agency_module_change: each agency's module subscriptions, append-only. Its insert
  trigger requires the change's routing audit event, of the agency and the matching action, for
  every row. The rows this migration writes for the agencies that already exist (source MIGRATION,
  no event) are written before the triggers are installed, so no later insert, by any login, can
  write a row without its event (Codex, PR #544).
- Every agency that exists now subscribes to Ambulance checks ("An agency that existed before this
  amendment subscribes to Ambulance checks").
- routing_provisioning_request.modules: the modules a request names. A request made before this
  migration names Ambulance checks. The update trigger keeps the column fixed like the request's
  other fields; its text is 0003's with that one term added, and reversing restores 0003's.
"""

import importlib

import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone

import cya.accounts.fields

PREVIOUS = importlib.import_module("cya.routing.migrations.0003_provisioning_change_actor")

REQUEST_BU = "cya_routing_provisioning_request_bu"
FIXED_TERM = "OR NOT (BINARY OLD.`requested_at` <=> BINARY NEW.`requested_at`) THEN"
if PREVIOUS.AFTER.count(FIXED_TERM) != 1:
    raise RuntimeError(f"0003's {REQUEST_BU} is not the text this migration changes")
REQUEST_BU_AFTER = PREVIOUS.AFTER.replace(
    FIXED_TERM,
    "OR NOT (BINARY OLD.`requested_at` <=> BINARY NEW.`requested_at`) "
    "OR NOT (BINARY OLD.`modules` <=> BINARY NEW.`modules`) THEN",
)

APPEND_ONLY = [
    "CREATE TRIGGER `cya_routing_agency_module_change_bu` BEFORE UPDATE ON "
    "`routing_agency_module_change` FOR EACH ROW SIGNAL SQLSTATE '45000' "
    "SET MESSAGE_TEXT = 'append-only table'",
    "CREATE TRIGGER `cya_routing_agency_module_change_bd` BEFORE DELETE ON "
    "`routing_agency_module_change` FOR EACH ROW SIGNAL SQLSTATE '45000' "
    "SET MESSAGE_TEXT = 'append-only table'",
]
MODULE_CHANGE_BI = r"""CREATE TRIGGER `cya_routing_agency_module_change_bi` BEFORE INSERT ON `routing_agency_module_change`
FOR EACH ROW
BEGIN
  IF NOT EXISTS (
      SELECT 1 FROM `routing_audit_event` e
      WHERE e.id = NEW.audit_event_id
        AND e.agency_id = NEW.agency_id
        AND e.outcome = 'SUCCEEDED'
        AND e.target_type = 'agency' AND e.target_id = NEW.agency_id
        AND e.recorded_at = NEW.recorded_at
        AND ((NEW.subscribed AND e.action = 'AGENCY_MODULE_SUBSCRIBE')
             OR (NOT NEW.subscribed AND e.action = 'AGENCY_MODULE_END'))
        AND EXISTS (SELECT 1 FROM `routing_audit_outbox` o WHERE o.event_id = e.id)
    ) THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'a module change needs its audit event';
  END IF;
END"""

EXISTING_REASON = "An agency that existed before SPEC 16.0.0 keeps Ambulance checks."


def subscribe_existing(apps, schema_editor):
    """Every agency that exists now subscribes to Ambulance checks (TEN-7)."""
    alias = schema_editor.connection.alias
    Agency = apps.get_model("cya_routing", "Agency")
    Change = apps.get_model("cya_routing", "AgencyModuleChange")
    now = timezone.now()
    for agency_id in Agency.objects.using(alias).order_by("pk").values_list("pk", flat=True):
        Change.objects.using(alias).create(
            agency_id=agency_id,
            module="vehicle_checks",
            subscribed=True,
            source="MIGRATION",
            reason=EXISTING_REASON,
            recorded_at=now,
        )


class Migration(migrations.Migration):
    dependencies = [
        ("cya_routing", "0003_provisioning_change_actor"),
    ]

    operations = [
        migrations.CreateModel(
            name="AgencyModuleChange",
            fields=[
                (
                    "id",
                    cya.accounts.fields.IdentityIDField(
                        db_collation="ascii_bin",
                        default=cya.accounts.fields.new_ordered_id,
                        editable=False,
                        max_length=36,
                        primary_key=True,
                        serialize=False,
                    ),
                ),
                (
                    "module",
                    models.CharField(
                        choices=[
                            ("vehicle_checks", "Ambulance checks"),
                            ("inventory", "Inventory"),
                        ],
                        max_length=20,
                    ),
                ),
                ("subscribed", models.BooleanField()),
                (
                    "source",
                    models.CharField(
                        choices=[
                            ("MIGRATION", "Existing agency (SPEC 16.0.0)"),
                            ("PROVISIONING", "Chosen at setup"),
                            ("CONSOLE", "Changed in the console"),
                        ],
                        max_length=12,
                    ),
                ),
                ("reason", models.CharField(max_length=500)),
                ("recorded_at", models.DateTimeField()),
            ],
            options={
                "db_table": "routing_agency_module_change",
            },
        ),
        migrations.AddField(
            model_name="provisioningrequest",
            name="modules",
            field=models.CharField(default="vehicle_checks", max_length=64),
            preserve_default=False,
        ),
        migrations.AddConstraint(
            model_name="provisioningrequest",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    ("modules__regex", "^(inventory|vehicle_checks)(,(inventory|vehicle_checks))?$")
                ),
                name="routing_prov_modules",
            ),
        ),
        migrations.AddField(
            model_name="agencymodulechange",
            name="agency",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_routing.agency",
            ),
        ),
        migrations.AddField(
            model_name="agencymodulechange",
            name="audit_event",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="cya_routing.routingauditevent",
            ),
        ),
        migrations.AddIndex(
            model_name="agencymodulechange",
            index=models.Index(
                fields=["agency", "module", "recorded_at"], name="routing_module_change_agency"
            ),
        ),
        migrations.AddConstraint(
            model_name="agencymodulechange",
            constraint=models.CheckConstraint(
                condition=models.Q(("module__in", ["vehicle_checks", "inventory"])),
                name="routing_module_change_module",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencymodulechange",
            constraint=models.CheckConstraint(
                condition=models.Q(("source__in", ["MIGRATION", "PROVISIONING", "CONSOLE"])),
                name="routing_module_change_source",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencymodulechange",
            constraint=models.CheckConstraint(
                condition=models.Q(("reason", ""), _negated=True),
                name="routing_module_change_reason",
            ),
        ),
        migrations.AddConstraint(
            model_name="agencymodulechange",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("audit_event__isnull", True), ("source", "MIGRATION"), ("subscribed", True)
                    ),
                    models.Q(
                        models.Q(("source", "MIGRATION"), _negated=True),
                        ("audit_event__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="routing_module_change_event",
            ),
        ),
        # Before the triggers: these are the only rows written without an event.
        migrations.RunPython(subscribe_existing, migrations.RunPython.noop),
        migrations.RunSQL(
            sql=[*APPEND_ONLY, MODULE_CHANGE_BI],
            reverse_sql=[
                "DROP TRIGGER `cya_routing_agency_module_change_bi`",
                "DROP TRIGGER `cya_routing_agency_module_change_bd`",
                "DROP TRIGGER `cya_routing_agency_module_change_bu`",
            ],
        ),
        migrations.RunSQL(
            sql=[f"DROP TRIGGER `{REQUEST_BU}`", REQUEST_BU_AFTER],
            reverse_sql=[f"DROP TRIGGER `{REQUEST_BU}`", PREVIOUS.AFTER],
        ),
    ]
