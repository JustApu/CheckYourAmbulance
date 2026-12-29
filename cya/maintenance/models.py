"""Records of both maintenance modules (SPEC 19.0.0 §11, §18). Core owns them (TEN-7)."""

from datetime import date

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id
from cya.core.evidence import MAX_TEXT
from cya.core.fields import non_blank

GRANT_MODULES = ("vehicle_maintenance", "equipment_maintenance")
GRANT_ROLES = ("CREW", "SUPERVISOR", "SUPPLY_OFFICER", "VEHICLE_OFFICER", "ADMINISTRATOR")
GRANT_GROUPS = (
    "view",
    "record_work",
    "manage_rules",
    "costs",
    "contracts",
    "manage_equipment",
    "check_equipment",
    "manage_checks",
)
# Groups that only Equipment maintenance has.
EQUIPMENT_GROUPS = ("manage_equipment", "check_equipment", "manage_checks")
GRANT_EFFECTS = ("ALLOW", "NONE")
# As the readings of Ambulance checks, which core does not import; a test compares them.
READING_DIGITS = 10
READING_LIMIT = 10_000_000
# Costs as entered, with the digits Inventory gives a cost (SPEC 19.0.0 MCS-1).
COST_DIGITS, COST_PLACES = 14, 4
COST_LIMIT = 10 ** (COST_DIGITS - COST_PLACES)
QUANTITY_DIGITS, QUANTITY_PLACES = 10, 3
QUANTITY_LIMIT = 10 ** (QUANTITY_DIGITS - QUANTITY_PLACES)
# Files of one work record that are not removed (PHO-11).
MAX_FILES = 10


class MaintenanceGrant(models.Model):
    """Append-only revisions (MAZ-1 to MAZ-3); the latest per role, module and group is current.

    There is no deny entry: ALLOW gives the group to the role and NONE takes it away.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    module = models.CharField(max_length=32)
    group = models.CharField(max_length=20)
    built_in_role = models.CharField(max_length=30, null=True)  # noqa: DJ001 (exclusive role FK)
    custom_role = models.ForeignKey(
        "cya_authorization.CustomRole",
        null=True,
        on_delete=models.PROTECT,
        related_name="maintenance_grants",
    )
    effect = models.CharField(max_length=5)
    revision = models.PositiveIntegerField()
    prior_grant = models.ForeignKey("self", null=True, on_delete=models.PROTECT)
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "maintenance_grant"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_grant_org_id"),
            models.CheckConstraint(
                condition=(
                    models.Q(built_in_role__isnull=False, custom_role__isnull=True)
                    | models.Q(built_in_role__isnull=True, custom_role__isnull=False)
                ),
                name="maint_grant_one_role",
            ),
            models.CheckConstraint(
                condition=models.Q(built_in_role__in=GRANT_ROLES)
                | models.Q(built_in_role__isnull=True),
                name="maint_grant_role",
            ),
            models.CheckConstraint(
                condition=models.Q(module__in=GRANT_MODULES), name="maint_grant_module"
            ),
            models.CheckConstraint(
                condition=models.Q(group__in=GRANT_GROUPS), name="maint_grant_group"
            ),
            models.CheckConstraint(
                condition=~models.Q(group__in=EQUIPMENT_GROUPS)
                | models.Q(module="equipment_maintenance"),
                name="maint_grant_equipment_only",
            ),
            models.CheckConstraint(
                condition=models.Q(effect__in=GRANT_EFFECTS), name="maint_grant_effect"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(revision=1, prior_grant__isnull=True)
                    | models.Q(revision__gt=1, prior_grant__isnull=False)
                ),
                name="maint_grant_prior_revision",
            ),
        ]

    def __str__(self):
        role = self.built_in_role or self.custom_role_id
        return f"MaintenanceGrant {self.module}/{role}/{self.group}/{self.revision}"


TIME_UNITS = ("days", "weeks", "months", "years")
DISTANCE_UNITS = ("mi", "km")
# About a hundred years in each unit: past any real interval, and safe for date arithmetic.
MAX_TIME_AMOUNT = {"days": 36_500, "weeks": 5_200, "months": 1_200, "years": 100}
FIRST_START, LAST_START = date(1900, 1, 1), date(2199, 12, 31)
MAX_NAME = 120


def _usage_field(**options):
    return models.DecimalField(max_digits=READING_DIGITS, decimal_places=1, null=True, **options)


class _Revision(models.Model):
    """One append-only revision with its command and its actor; the newest one is current."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    revision = models.PositiveIntegerField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        abstract = True


class _RuleText(models.Model):
    """What a template or a rule says (MRL-2, MRL-5, MRL-8): at most one interval of each kind.

    A margin is the rule's own; null means the agency's.
    """

    name = models.CharField(max_length=MAX_NAME)
    instructions = models.CharField(max_length=MAX_TEXT, default="")
    time_amount = models.PositiveIntegerField(null=True)
    time_unit = models.CharField(max_length=6, null=True)  # noqa: DJ001 (no interval)
    time_margin_days = models.PositiveIntegerField(null=True)
    distance_amount = _usage_field()
    distance_unit = models.CharField(max_length=2, null=True)  # noqa: DJ001 (no interval)
    distance_margin = _usage_field()
    hours_amount = _usage_field()
    hours_margin = _usage_field()
    fixed_calendar = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    # Why it was made inactive, ended or restarted (MRL-7).
    reason = models.CharField(max_length=MAX_TEXT, null=True)  # noqa: DJ001 (none given)

    class Meta:
        abstract = True


def _rule_text_constraints(prefix):
    q = models.Q
    time_limits = q(time_amount__isnull=True, time_unit__isnull=True)
    for unit, most in MAX_TIME_AMOUNT.items():
        time_limits |= q(time_unit=unit, time_amount__gte=1, time_amount__lte=most)
    # Months and years are checked exactly by the command, on their shortest possible length.
    time_margin = q(time_margin_days__isnull=True)
    for unit, days in {"days": 1, "weeks": 7, "months": 31, "years": 366}.items():
        time_margin |= q(time_unit=unit, time_margin_days__lt=models.F("time_amount") * days)

    def usage(kind):
        amount, margin = f"{kind}_amount", f"{kind}_margin"
        return q(**{f"{amount}__isnull": True, f"{margin}__isnull": True}) | (
            q(**{f"{amount}__gt": 0, f"{amount}__lt": READING_LIMIT})
            & (
                q(**{f"{margin}__isnull": True})
                | q(**{f"{margin}__gte": 0, f"{margin}__lt": models.F(amount)})
            )
        )

    return [
        models.UniqueConstraint(fields=["organization", "id"], name=f"{prefix}_org_id"),
        models.CheckConstraint(condition=non_blank("name"), name=f"{prefix}_name"),
        models.CheckConstraint(
            condition=q(reason__isnull=True) | non_blank("reason"), name=f"{prefix}_reason"
        ),
        models.CheckConstraint(condition=q(revision__gte=1), name=f"{prefix}_revision"),
        models.CheckConstraint(
            condition=q(time_amount__isnull=False)
            | q(distance_amount__isnull=False)
            | q(hours_amount__isnull=False),
            name=f"{prefix}_interval",
        ),
        models.CheckConstraint(condition=time_limits, name=f"{prefix}_time"),
        models.CheckConstraint(condition=time_margin, name=f"{prefix}_time_margin"),
        models.CheckConstraint(
            condition=q(distance_amount__isnull=True, distance_unit__isnull=True)
            | q(distance_amount__isnull=False, distance_unit__in=DISTANCE_UNITS),
            name=f"{prefix}_distance_unit",
        ),
        models.CheckConstraint(condition=usage("distance"), name=f"{prefix}_distance"),
        models.CheckConstraint(condition=usage("hours"), name=f"{prefix}_hours"),
        models.CheckConstraint(
            condition=q(fixed_calendar=False) | q(time_amount__isnull=False),
            name=f"{prefix}_fixed",
        ),
    ]


class MaintenanceTemplate(_Revision, _RuleText):
    """A rule template (MRL-1). ``template_key`` is the template; each row is one revision."""

    template_key = IdentityIDField()
    module = models.CharField(max_length=32)

    class Meta:
        db_table = "maintenance_template"
        constraints = [
            *_rule_text_constraints("maint_tpl"),
            models.UniqueConstraint(
                fields=["organization", "template_key", "revision"], name="maint_tpl_key_revision"
            ),
            models.CheckConstraint(
                condition=models.Q(module__in=GRANT_MODULES), name="maint_tpl_module"
            ),
            models.CheckConstraint(
                condition=models.Q(module="vehicle_maintenance")
                | models.Q(distance_amount__isnull=True, hours_amount__isnull=True),
                name="maint_tpl_equipment_time",
            ),
        ]

    def __str__(self):
        return f"MaintenanceTemplate {self.template_key}/{self.revision}"


# A rule, a work record or a draft is of one vehicle or of one asset.
ONE_SUBJECT = models.Q(vehicle_id__isnull=False, asset_id__isnull=True) | models.Q(
    vehicle_id__isnull=True, asset_id__isnull=False
)


class MaintenanceRule(models.Model):
    """A rule's identity: one vehicle or one asset for good (MRL-1)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    # Exactly one, each another module's row: cya_module_links holds the keys (docs/modules.md).
    vehicle_id = IdentityIDField(null=True)
    asset_id = IdentityIDField(null=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "maintenance_rule"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_rule_org_id"),
            models.CheckConstraint(condition=ONE_SUBJECT, name="maint_rule_subject"),
        ]

    def __str__(self):
        return f"MaintenanceRule {self.pk}"


class MaintenanceRuleVersion(_Revision, _RuleText):
    """One version of a rule, with the point it counts from (MRL-4, MRL-7).

    ``event`` says what made it. An ended rule is inactive and can only be restarted, which
    gives it a new starting point.
    """

    EVENTS = ("CREATED", "CHANGED", "ENDED", "RESTARTED")

    rule = models.ForeignKey(MaintenanceRule, on_delete=models.PROTECT, related_name="versions")
    event = models.CharField(max_length=9)
    # The template revision it was made from, for history only: the rule never follows it.
    source_template = models.ForeignKey(
        MaintenanceTemplate, null=True, on_delete=models.PROTECT, related_name="+"
    )
    start_on = models.DateField()
    start_odometer = _usage_field()
    start_odometer_unit = models.CharField(max_length=2, null=True)  # noqa: DJ001 (not known)
    start_hours = _usage_field()

    class Meta:
        db_table = "maintenance_rule_version"
        constraints = [
            *_rule_text_constraints("maint_rule_v"),
            models.UniqueConstraint(
                fields=["organization", "rule", "revision"], name="maint_rule_v_rule_revision"
            ),
            models.CheckConstraint(
                condition=models.Q(event="CREATED", revision=1, active=True)
                | models.Q(event__in=("CHANGED", "RESTARTED"), revision__gt=1, active=True)
                | models.Q(event="ENDED", revision__gt=1, active=False, reason__isnull=False),
                name="maint_rule_v_event",
            ),
            models.CheckConstraint(
                condition=models.Q(start_on__gte=FIRST_START, start_on__lte=LAST_START),
                name="maint_rule_v_start_on",
            ),
            models.CheckConstraint(
                condition=models.Q(start_odometer__isnull=True, start_odometer_unit__isnull=True)
                | models.Q(
                    start_odometer__gte=0,
                    start_odometer__lt=READING_LIMIT,
                    start_odometer_unit__in=DISTANCE_UNITS,
                ),
                name="maint_rule_v_start_odo",
            ),
            models.CheckConstraint(
                condition=models.Q(start_hours__isnull=True)
                | models.Q(start_hours__gte=0, start_hours__lt=READING_LIMIT),
                name="maint_rule_v_start_hours",
            ),
        ]

    def __str__(self):
        return f"MaintenanceRuleVersion {self.rule_id}/{self.revision}"


class MaintenanceSetting(_Revision):
    """The agency's warning margins for one module (MRL-8). No row means the starting margins."""

    module = models.CharField(max_length=32)
    time_margin_days = models.PositiveIntegerField()
    # Vehicle maintenance only: equipment rules have no usage interval (MRL-2).
    margin_mi = _usage_field()
    margin_km = _usage_field()
    margin_hours = _usage_field()

    class Meta:
        db_table = "maintenance_setting"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_set_org_id"),
            models.UniqueConstraint(
                fields=["organization", "module", "revision"], name="maint_set_module_revision"
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="maint_set_revision"),
            models.CheckConstraint(
                condition=models.Q(time_margin_days__lte=MAX_TIME_AMOUNT["days"]),
                name="maint_set_days",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    module="vehicle_maintenance",
                    margin_mi__gte=0,
                    margin_mi__lt=READING_LIMIT,
                    margin_km__gte=0,
                    margin_km__lt=READING_LIMIT,
                    margin_hours__gte=0,
                    margin_hours__lt=READING_LIMIT,
                )
                | models.Q(
                    module="equipment_maintenance",
                    margin_mi__isnull=True,
                    margin_km__isnull=True,
                    margin_hours__isnull=True,
                ),
                name="maint_set_margins",
            ),
        ]

    def __str__(self):
        return f"MaintenanceSetting {self.module}/{self.revision}"


ALERT_MODULES = ("vehicle_maintenance", "equipment_maintenance")
ALERT_STAGES = ("DUE_SOON", "OVERDUE")
ALERT_OUTCOMES = ("SENT", "BASELINE", "BACKDATED")


class MaintenanceAlertEvent(models.Model):
    """One module/subject due-cycle event, including baselines and suppressed past entries."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    module = models.CharField(max_length=32)
    subject_kind = models.CharField(max_length=16)
    subject_id = IdentityIDField()
    rule_id = IdentityIDField()
    cycle_key = models.CharField(max_length=64, db_collation="ascii_bin")
    stage = models.CharField(max_length=10)
    outcome = models.CharField(max_length=10)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, db_constraint=False, related_name="+"
    )
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "maintenance_alert_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_alert_e_org_id"),
            models.UniqueConstraint(
                fields=[
                    "organization",
                    "module",
                    "subject_kind",
                    "subject_id",
                    "rule_id",
                    "cycle_key",
                    "stage",
                ],
                name="maint_alert_e_transition",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(module="vehicle_maintenance", subject_kind="vehicle")
                    | models.Q(module="equipment_maintenance", subject_kind="asset")
                ),
                name="maint_alert_e_module_subject",
            ),
            models.CheckConstraint(
                condition=models.Q(stage__in=ALERT_STAGES), name="maint_alert_e_stage"
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__in=ALERT_OUTCOMES), name="maint_alert_e_outcome"
            ),
            models.CheckConstraint(
                condition=models.Q(cycle_key__regex=r"^[0-9a-f]{64}$"),
                name="maint_alert_e_cycle",
            ),
        ]

    def __str__(self):
        return f"MaintenanceAlertEvent {self.module}/{self.stage}/{self.outcome} ({self.pk})"


class MaintenanceAlert(models.Model):
    """One visible due-state transition for one recipient and one due cycle (MAL-3)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    event = models.ForeignKey(
        MaintenanceAlertEvent, on_delete=models.PROTECT, db_constraint=False, related_name="alerts"
    )
    recipient_user = models.ForeignKey(
        "cya_accounts.User", on_delete=models.PROTECT, db_constraint=False
    )
    outbox = models.OneToOneField(
        "cya_notifications.NotificationOutbox",
        on_delete=models.PROTECT,
        related_name="+",
        db_constraint=False,
    )

    class Meta:
        db_table = "maintenance_alert"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_alert_org_id"),
            models.UniqueConstraint(
                fields=["organization", "event", "recipient_user"], name="maint_alert_recipient"
            ),
        ]

    def __str__(self):
        return f"MaintenanceAlert {self.event_id}/{self.recipient_user_id}"


WORK_KINDS = ("PREVENTIVE", "REPAIR", "OTHER")
MAX_PERFORMER = 200


class MaintenanceWork(models.Model):
    """A posted work record's identity: one vehicle or one asset for good (MWK-1)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    # Exactly one, each another module's row: cya_module_links holds the keys (docs/modules.md).
    vehicle_id = IdentityIDField(null=True)
    asset_id = IdentityIDField(null=True)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "maintenance_work"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_work_org_id"),
            models.CheckConstraint(condition=ONE_SUBJECT, name="maint_work_subject"),
        ]

    def __str__(self):
        return f"MaintenanceWork {self.pk}"


class MaintenanceWorkVersion(_Revision):
    """What a work record says (MWK-4): the newest version is in effect, unless it is VOIDED.

    A reading is named by its first entry; what it says now belongs to the reading's own history.
    """

    EVENTS = ("POSTED", "CORRECTED", "VOIDED")

    work = models.ForeignKey(MaintenanceWork, on_delete=models.PROTECT, related_name="versions")
    event = models.CharField(max_length=9)
    reason = models.CharField(max_length=MAX_TEXT, null=True)  # noqa: DJ001 (none when posted)
    kind = models.CharField(max_length=10)
    performed_at = models.DateTimeField()
    description = models.CharField(max_length=MAX_TEXT)
    # Who did it: the agency itself, named in text, or a service vendor (MWK-1). The vendor is a
    # row of the supplier directory: cya_module_links holds the key.
    performed_by = models.CharField(max_length=MAX_PERFORMER, default="")
    vendor_id = IdentityIDField(null=True)
    odometer_reading_id = IdentityIDField(null=True)
    hours_reading_id = IdentityIDField(null=True)

    class Meta:
        db_table = "maintenance_work_version"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_work_v_org_id"),
            models.UniqueConstraint(
                fields=["organization", "work", "revision"], name="maint_work_v_revision"
            ),
            models.CheckConstraint(
                condition=models.Q(event="POSTED", revision=1, reason__isnull=True)
                | (
                    models.Q(event__in=("CORRECTED", "VOIDED"), revision__gt=1)
                    & non_blank("reason")
                ),
                name="maint_work_v_event",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=WORK_KINDS), name="maint_work_v_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(performed_at__lte=models.F("recorded_at")),
                name="maint_work_v_past",
            ),
            models.CheckConstraint(condition=non_blank("description"), name="maint_work_v_text"),
            models.CheckConstraint(
                condition=(models.Q(vendor_id__isnull=True) & non_blank("performed_by"))
                | models.Q(vendor_id__isnull=False, performed_by=""),
                name="maint_work_v_performer",
            ),
        ]

    def __str__(self):
        return f"MaintenanceWorkVersion {self.work_id}/{self.revision}"


class MaintenanceCompletion(models.Model):
    """A rule that one version of a work record completes (MWK-5)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    version = models.ForeignKey(
        MaintenanceWorkVersion, on_delete=models.PROTECT, related_name="rules"
    )
    rule = models.ForeignKey(MaintenanceRule, on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "maintenance_completion"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_work_r_org_id"),
            models.UniqueConstraint(fields=["version", "rule"], name="maint_work_r_once"),
        ]

    def __str__(self):
        return f"MaintenanceCompletion {self.version_id}/{self.rule_id}"


class MaintenanceWorkLine(models.Model):
    """One cost of one version of a work record, or its invoice number (MCS-1).

    What is missing is unknown, not zero. Only the costs group reads these rows (MCS-2).
    """

    KINDS = ("PART", "LABOR", "OTHER", "TAX", "TOTAL", "INVOICE")

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    version = models.ForeignKey(
        MaintenanceWorkVersion, on_delete=models.PROTECT, related_name="lines"
    )
    position = models.PositiveSmallIntegerField()
    kind = models.CharField(max_length=7)
    # The part, or the invoice number.
    description = models.CharField(max_length=MAX_TEXT, default="")
    # How many of a part, or the hours of labor.
    quantity = models.DecimalField(
        max_digits=QUANTITY_DIGITS, decimal_places=QUANTITY_PLACES, null=True
    )
    unit_cost = models.DecimalField(max_digits=COST_DIGITS, decimal_places=COST_PLACES, null=True)
    amount = models.DecimalField(max_digits=COST_DIGITS, decimal_places=COST_PLACES, null=True)

    class Meta:
        db_table = "maintenance_work_line"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_work_l_org_id"),
            models.UniqueConstraint(fields=["version", "position"], name="maint_work_l_position"),
            models.CheckConstraint(
                condition=(models.Q(kind="PART", amount__isnull=True) & non_blank("description"))
                | (
                    models.Q(kind="LABOR", description="", unit_cost__isnull=True)
                    & (models.Q(quantity__isnull=False) | models.Q(amount__isnull=False))
                )
                | models.Q(
                    kind__in=("OTHER", "TAX", "TOTAL"),
                    description="",
                    quantity__isnull=True,
                    unit_cost__isnull=True,
                    amount__isnull=False,
                )
                | (
                    models.Q(
                        kind="INVOICE",
                        quantity__isnull=True,
                        unit_cost__isnull=True,
                        amount__isnull=True,
                    )
                    & non_blank("description")
                ),
                name="maint_work_l_kind",
            ),
            models.CheckConstraint(
                condition=(models.Q(quantity__isnull=True) | models.Q(quantity__gte=0))
                & (models.Q(unit_cost__isnull=True) | models.Q(unit_cost__gte=0))
                & (models.Q(amount__isnull=True) | models.Q(amount__gte=0)),
                name="maint_work_l_amounts",
            ),
        ]

    def __str__(self):
        return f"MaintenanceWorkLine {self.version_id}/{self.position}"


class MaintenanceWorkDraft(models.Model):
    """Work not posted yet (MWK-2). It changes nothing, may be incomplete, and is never deleted.

    The only maintenance row that is edited in place; each save raises its revision, and the
    audit keeps who saved what.
    """

    STATES = ("OPEN", "POSTED", "CANCELLED")

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    vehicle_id = IdentityIDField(null=True)
    asset_id = IdentityIDField(null=True)
    revision = models.PositiveIntegerField(default=1)
    state = models.CharField(max_length=9, default="OPEN")
    work = models.OneToOneField(
        MaintenanceWork, null=True, on_delete=models.PROTECT, related_name="+"
    )
    kind = models.CharField(max_length=10)
    performed_at = models.DateTimeField(null=True)
    description = models.CharField(max_length=MAX_TEXT, default="")
    performed_by = models.CharField(max_length=MAX_PERFORMER, default="")
    vendor_id = IdentityIDField(null=True)
    # As costs.as_json() writes them; an empty object when none were entered. Only the costs group
    # reads or changes them (MCS-2).
    costs = models.JSONField(default=dict)
    odometer = _usage_field()
    odometer_unit = models.CharField(max_length=2, null=True)  # noqa: DJ001 (no reading)
    hours = _usage_field()
    rule_ids = models.JSONField(default=list)
    created_by = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField()
    # The command that wrote what the row says now.
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "maintenance_work_draft"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_work_d_org_id"),
            models.CheckConstraint(condition=ONE_SUBJECT, name="maint_work_d_subject"),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="maint_work_d_rev"),
            models.CheckConstraint(
                condition=models.Q(state__in=("OPEN", "CANCELLED"), work__isnull=True)
                | models.Q(state="POSTED", work__isnull=False),
                name="maint_work_d_state",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=WORK_KINDS), name="maint_work_d_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(odometer__isnull=True, odometer_unit__isnull=True)
                | models.Q(
                    odometer__gte=0, odometer__lt=READING_LIMIT, odometer_unit__in=DISTANCE_UNITS
                ),
                name="maint_work_d_odometer",
            ),
            models.CheckConstraint(
                condition=models.Q(hours__isnull=True)
                | models.Q(hours__gte=0, hours__lt=READING_LIMIT),
                name="maint_work_d_hours",
            ),
            # Assets have no readings (MRL-2).
            models.CheckConstraint(
                condition=models.Q(asset_id__isnull=True)
                | models.Q(odometer__isnull=True, hours__isnull=True),
                name="maint_work_d_asset_time",
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "state", "recorded_at"], name="maint_work_d_open"),
        ]

    def __str__(self):
        return f"MaintenanceWorkDraft {self.pk}"


class MaintenanceProblemLink(_Revision):
    """Linking or unlinking a problem (MWK-7); the newest event for the pair says which.

    It changes nothing about the problem or the work.
    """

    EVENTS = ("LINKED", "UNLINKED")

    work = models.ForeignKey(MaintenanceWork, on_delete=models.PROTECT, related_name="+")
    # A problem belongs to Ambulance checks: cya_module_links holds the key.
    problem_id = IdentityIDField()
    event = models.CharField(max_length=8)

    class Meta:
        db_table = "maintenance_problem_link"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_work_p_org_id"),
            models.UniqueConstraint(
                fields=["organization", "work", "problem_id", "revision"],
                name="maint_work_p_revision",
            ),
            models.CheckConstraint(
                condition=models.Q(event__in=("LINKED", "UNLINKED")), name="maint_work_p_event"
            ),
        ]
        indexes = [
            models.Index(fields=["organization", "problem_id"], name="maint_work_p_problem"),
        ]

    def __str__(self):
        return f"MaintenanceProblemLink {self.work_id}/{self.problem_id}/{self.revision}"


class MaintenanceFile(models.Model):
    """One photo or document of a draft, of posted work or of a contract, with a stored file of its
    own (PHO-11).

    ``sequence`` numbers the files of a work record and of the draft it came from together, and
    those of a contract. A contract's are never shown by number: that would count withheld ones.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    draft = models.ForeignKey(
        MaintenanceWorkDraft, null=True, on_delete=models.PROTECT, related_name="files"
    )
    work = models.ForeignKey(
        MaintenanceWork, null=True, on_delete=models.PROTECT, related_name="files"
    )
    contract = models.ForeignKey(
        "cya_maintenance.MaintenanceContract",
        null=True,
        on_delete=models.PROTECT,
        related_name="files",
    )
    # Which module's subjects a contract's file is about (MCO-1); empty for a file of work.
    about = models.CharField(max_length=7, default="", blank=True)
    stored_file = models.OneToOneField(
        "cya_stored_files.StoredFile", on_delete=models.PROTECT, related_name="+"
    )
    sequence = models.PositiveIntegerField()
    # As it was added; its newest INVOICE or NOT_INVOICE event says what it is now.
    invoice = models.BooleanField()
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    operation_id = IdentityIDField()
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "maintenance_file"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_file_org_id"),
            models.UniqueConstraint(
                fields=["organization", "operation_id"], name="maint_file_operation"
            ),
            models.UniqueConstraint(fields=["draft", "sequence"], name="maint_file_draft_seq"),
            models.UniqueConstraint(fields=["work", "sequence"], name="maint_file_work_seq"),
            models.CheckConstraint(condition=models.Q(sequence__gte=1), name="maint_file_seq"),
            models.UniqueConstraint(fields=["contract", "sequence"], name="maint_file_con_seq"),
            models.CheckConstraint(
                condition=models.Q(
                    draft__isnull=False, work__isnull=True, contract__isnull=True, about=""
                )
                | models.Q(draft__isnull=True, work__isnull=False, contract__isnull=True, about="")
                | models.Q(
                    draft__isnull=True,
                    work__isnull=True,
                    contract__isnull=False,
                    about__in=("vehicle", "asset", "both"),
                ),
                name="maint_file_one_owner",
            ),
        ]

    def __str__(self):
        return f"MaintenanceFile {self.pk}"


class MaintenanceFileEvent(models.Model):
    """What happened to a file: marked as an invoice or not, removed, then purged (PHO-11, PHO-7).

    A purge replayed after a restore is a named service's, with no user.
    """

    EVENTS = ("INVOICE", "NOT_INVOICE", "REMOVE", "PURGE")

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    file = models.ForeignKey(MaintenanceFile, on_delete=models.PROTECT, related_name="events")
    sequence = models.PositiveIntegerField()
    event_type = models.CharField(max_length=11)
    reason = models.CharField(max_length=MAX_TEXT, default="")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    operation_id = IdentityIDField()
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )
    service_identity = models.CharField(max_length=200, default="")
    job_key = models.CharField(max_length=200, default="")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "maintenance_file_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_file_e_org_id"),
            models.UniqueConstraint(
                fields=["organization", "operation_id"], name="maint_file_e_operation"
            ),
            models.UniqueConstraint(fields=["file", "sequence"], name="maint_file_e_seq"),
            models.CheckConstraint(
                condition=models.Q(event_type__in=("INVOICE", "NOT_INVOICE"), reason="")
                | (models.Q(event_type__in=("REMOVE", "PURGE")) & non_blank("reason")),
                name="maint_file_e_type",
            ),
        ]

    def __str__(self):
        return f"MaintenanceFileEvent {self.file_id}/{self.sequence}"


CONTRACT_KINDS = ("WARRANTY", "SERVICE")


class MaintenanceContract(models.Model):
    """The identity of a warranty or service contract (MCO-1), shared by both modules.

    Each group of details that MCO-6 shows to different people is a table of its own, with its own
    revisions, so nothing about a withheld detail can be read from another table.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "maintenance_contract"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_org_id"),
        ]

    def __str__(self):
        return f"MaintenanceContract {self.pk}"


class MaintenanceContractVersion(_Revision):
    """What everyone with *contracts* in either module sees; an ended contract is final (MCO-3)."""

    EVENTS = ("CREATED", "CHANGED", "ENDED")

    contract = models.ForeignKey(
        MaintenanceContract, on_delete=models.PROTECT, related_name="versions"
    )
    event = models.CharField(max_length=7)
    kind = models.CharField(max_length=8)
    name = models.CharField(max_length=MAX_PERFORMER)
    number = models.CharField(max_length=MAX_PERFORMER, default="")
    # A row of the supplier directory (MVN-1): cya_module_links holds the key.
    vendor_id = IdentityIDField()
    ended_on = models.DateField(null=True)

    class Meta:
        db_table = "maintenance_contract_version"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_v_org_id"),
            models.UniqueConstraint(
                fields=["organization", "contract", "revision"], name="maint_con_v_revision"
            ),
            models.CheckConstraint(
                condition=models.Q(event="CREATED", revision=1, ended_on__isnull=True)
                | models.Q(event="CHANGED", revision__gt=1, ended_on__isnull=True)
                | models.Q(event="ENDED", revision__gt=1, ended_on__isnull=False),
                name="maint_con_v_event",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=CONTRACT_KINDS), name="maint_con_v_kind"
            ),
            models.CheckConstraint(condition=non_blank("name"), name="maint_con_v_name"),
        ]

    def __str__(self):
        return f"MaintenanceContractVersion {self.contract_id}/{self.revision}"


class MaintenanceContractReason(models.Model):
    """Why a contract ended early: text about both modules, so apart from the version (MCO-6)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    version = models.OneToOneField(
        MaintenanceContractVersion, on_delete=models.PROTECT, related_name="ending"
    )
    reason = models.CharField(max_length=MAX_TEXT)

    class Meta:
        db_table = "maintenance_contract_reason"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_r_org_id"),
            models.CheckConstraint(condition=non_blank("reason"), name="maint_con_r_text"),
        ]

    def __str__(self):
        return f"MaintenanceContractReason {self.version_id}"


class MaintenanceContractTerm(_Revision):
    """The dates of one numbered term; a renewal is the next number (MCO-2)."""

    contract = models.ForeignKey(
        MaintenanceContract, on_delete=models.PROTECT, related_name="terms"
    )
    number = models.PositiveSmallIntegerField()
    start_on = models.DateField()
    end_on = models.DateField(null=True)
    removed = models.BooleanField(default=False)

    class Meta:
        db_table = "maintenance_contract_term"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_t_org_id"),
            models.UniqueConstraint(
                fields=["organization", "contract", "number", "revision"],
                name="maint_con_t_revision",
            ),
            models.CheckConstraint(
                condition=models.Q(number__gte=1)
                & (models.Q(end_on__isnull=True) | models.Q(end_on__gte=models.F("start_on"))),
                name="maint_con_t_dates",
            ),
            models.CheckConstraint(
                condition=models.Q(removed=False) | models.Q(revision__gt=1),
                name="maint_con_t_removed",
            ),
        ]

    def __str__(self):
        return f"MaintenanceContractTerm {self.contract_id}/{self.number}/{self.revision}"


class MaintenanceContractCost(_Revision):
    """What one term costs. No row, or no amount, is unknown and never zero (MCS-1)."""

    contract = models.ForeignKey(
        MaintenanceContract, on_delete=models.PROTECT, related_name="costs"
    )
    number = models.PositiveSmallIntegerField()
    amount = models.DecimalField(max_digits=COST_DIGITS, decimal_places=COST_PLACES, null=True)

    class Meta:
        db_table = "maintenance_contract_cost"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_c_org_id"),
            models.UniqueConstraint(
                fields=["organization", "contract", "number", "revision"],
                name="maint_con_c_revision",
            ),
            models.CheckConstraint(
                condition=models.Q(amount__isnull=True) | models.Q(amount__gte=0),
                name="maint_con_c_amount",
            ),
        ]

    def __str__(self):
        return f"MaintenanceContractCost {self.contract_id}/{self.number}/{self.revision}"


class MaintenanceContractCoverage(_Revision):
    """What the contract covers, in text, written apart for vehicles and for equipment (MCO-1)."""

    contract = models.ForeignKey(
        MaintenanceContract, on_delete=models.PROTECT, related_name="coverage"
    )
    subject_kind = models.CharField(max_length=7)
    text = models.CharField(max_length=MAX_TEXT, default="")

    class Meta:
        db_table = "maintenance_contract_coverage"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_x_org_id"),
            models.UniqueConstraint(
                fields=["organization", "contract", "subject_kind", "revision"],
                name="maint_con_x_revision",
            ),
            models.CheckConstraint(
                condition=models.Q(subject_kind__in=("vehicle", "asset")), name="maint_con_x_kind"
            ),
        ]

    def __str__(self):
        return f"MaintenanceContractCoverage {self.contract_id}/{self.subject_kind}"


class MaintenanceContractSubject(_Revision):
    """A vehicle or asset added to a contract or removed from it; the rows date its cover (MCO-4)."""

    EVENTS = ("ADDED", "REMOVED")

    contract = models.ForeignKey(
        MaintenanceContract, on_delete=models.PROTECT, related_name="subjects"
    )
    vehicle_id = IdentityIDField(null=True)
    asset_id = IdentityIDField(null=True)
    event = models.CharField(max_length=7)

    class Meta:
        db_table = "maintenance_contract_subject"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_s_org_id"),
            models.UniqueConstraint(
                fields=["organization", "contract", "vehicle_id", "revision"],
                name="maint_con_s_vehicle",
            ),
            models.UniqueConstraint(
                fields=["organization", "contract", "asset_id", "revision"],
                name="maint_con_s_asset",
            ),
            models.CheckConstraint(condition=ONE_SUBJECT, name="maint_con_s_subject"),
            models.CheckConstraint(
                condition=models.Q(event__in=("ADDED", "REMOVED")), name="maint_con_s_event"
            ),
        ]

    def __str__(self):
        return f"MaintenanceContractSubject {self.contract_id}/{self.event}"


class MaintenanceContractLink(_Revision):
    """Linking a contract to work, or undoing it (MCO-5). It claims nothing and changes no cost."""

    EVENTS = ("LINKED", "UNLINKED")

    work = models.ForeignKey(MaintenanceWork, on_delete=models.PROTECT, related_name="+")
    contract = models.ForeignKey(MaintenanceContract, on_delete=models.PROTECT, related_name="+")
    event = models.CharField(max_length=8)

    class Meta:
        db_table = "maintenance_contract_link"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_l_org_id"),
            models.UniqueConstraint(
                fields=["organization", "work", "contract", "revision"],
                name="maint_con_l_revision",
            ),
            models.CheckConstraint(
                condition=models.Q(event__in=("LINKED", "UNLINKED")), name="maint_con_l_event"
            ),
        ]

    def __str__(self):
        return f"MaintenanceContractLink {self.work_id}/{self.contract_id}/{self.revision}"


class MaintenanceContractAlertEvent(models.Model):
    """One contract that entered a warning interval or expired, for one module (MAL-1, MAL-3)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    module = models.CharField(max_length=32)
    contract = models.ForeignKey(MaintenanceContract, on_delete=models.PROTECT, related_name="+")
    # The term that the cover ends with, and its last day: a changed or added term is a new event.
    number = models.PositiveIntegerField()
    end_on = models.DateField()
    # The warning interval that it entered; 0 when it expired.
    days = models.PositiveIntegerField()
    outcome = models.CharField(max_length=10)
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "maintenance_contract_alert_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_e_org_id"),
            models.UniqueConstraint(
                fields=["organization", "module", "contract", "number", "end_on", "days"],
                name="maint_con_e_once",
            ),
            models.CheckConstraint(
                condition=models.Q(module__in=("vehicle_maintenance", "equipment_maintenance")),
                name="maint_con_e_module",
            ),
            models.CheckConstraint(condition=models.Q(days__lte=365), name="maint_con_e_days"),
            models.CheckConstraint(
                condition=models.Q(outcome__in=ALERT_OUTCOMES), name="maint_con_e_outcome"
            ),
        ]

    def __str__(self):
        return f"MaintenanceContractAlertEvent {self.module}/{self.contract_id}/{self.days}"


class MaintenanceContractAlert(models.Model):
    """One event told to one person, in the daily email (MAL-3)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )
    event = models.ForeignKey(
        MaintenanceContractAlertEvent, on_delete=models.PROTECT, related_name="alerts"
    )
    recipient_user = models.ForeignKey(
        "cya_accounts.User", on_delete=models.PROTECT, related_name="+"
    )
    outbox = models.OneToOneField(
        "cya_notifications.NotificationOutbox", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "maintenance_contract_alert"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="maint_con_a_org_id"),
            models.UniqueConstraint(
                fields=["organization", "event", "recipient_user"], name="maint_con_a_recipient"
            ),
        ]

    def __str__(self):
        return f"MaintenanceContractAlert {self.event_id}/{self.recipient_user_id}"
