"""Asset-owned checklists, their drafts, versions, schedules and templates (SPEC §11.12)."""

from datetime import date

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id
from cya.core.expiry_warnings import MAX_EXPIRY_DAYS
from cya.core.fields import non_blank
from cya.maintenance.check_schedule import MAX_SECONDS
from cya.maintenance.models import MAX_TIME_AMOUNT

ITEM_KINDS = ("condition", "count", "measurement", "expiration_date")
MAX_CHECKLIST_ITEMS = 100
MAX_ITEM_NAME = 200
MAX_ITEM_INSTRUCTIONS = 2_000
MAX_UNIT_LENGTH = 40
# The same limits as a maintenance rule's interval and dates.
MAX_EVERY = {unit: MAX_TIME_AMOUNT[unit] for unit in ("days", "months")}
FIRST_DATES = (date(1900, 1, 1), date(2199, 12, 31))
ALL_WEEKDAYS = 127
# What a revision says; all of it is empty when the schedule has ended.
SCHEDULE_FIELDS = (
    "repeat",
    "weekdays",
    "every",
    "first_date",
    "due_time",
    "window_seconds",
    "grace_seconds",
    "zone",
)


class EquipmentChecklist(models.Model):
    """An asset's checklist identity, created when its first version is published."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    asset_id = IdentityIDField()
    recorded_at = models.DateTimeField()
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "equipment_checklist"
        constraints = [
            models.UniqueConstraint(fields=("organization", "id"), name="eq_chk_org_id"),
            models.UniqueConstraint(
                fields=("organization", "id", "asset_id"), name="eq_chk_org_id_asset"
            ),
        ]

    def __str__(self):
        return str(self.pk)


class EquipmentChecklistOpen(models.Model):
    """One pointer to the checklist currently in use for an asset, absent after it ends."""

    checklist_id = IdentityIDField(primary_key=True)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    asset_id = IdentityIDField()
    recorded_at = models.DateTimeField()
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "equipment_checklist_open"
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "asset_id"), name="eq_chk_open_org_asset"
            ),
            models.UniqueConstraint(
                fields=("organization", "checklist_id", "asset_id"),
                name="eq_chk_open_org_chk_asset",
            ),
        ]

    def __str__(self):
        return str(self.pk)


class EquipmentChecklistEnd(models.Model):
    """The immutable reason and time a checklist ended."""

    checklist_id = IdentityIDField(primary_key=True)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    asset_id = IdentityIDField()
    reason = models.CharField(max_length=2_000)
    recorded_at = models.DateTimeField()
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "equipment_checklist_end"
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "checklist_id", "asset_id"),
                name="eq_chk_end_org_chk_asset",
            ),
            models.CheckConstraint(condition=non_blank("reason"), name="eq_chk_end_reason"),
        ]

    def __str__(self):
        return str(self.pk)


class EquipmentChecklistItem(models.Model):
    """Stable identity of an item created when a draft is first published."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    checklist_id = IdentityIDField()
    asset_id = IdentityIDField()
    kind = models.CharField(max_length=20)
    recorded_at = models.DateTimeField()
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "equipment_checklist_item"
        constraints = [
            models.UniqueConstraint(fields=("organization", "id"), name="eq_chk_item_org_id"),
            models.UniqueConstraint(
                fields=("organization", "id", "kind"), name="eq_chk_item_identity_kind"
            ),
            models.UniqueConstraint(
                fields=("organization", "id", "checklist_id", "asset_id"),
                name="eq_chk_item_identity_pin",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=ITEM_KINDS), name="eq_chk_item_kind"
            ),
        ]

    def __str__(self):
        return str(self.pk)


class EquipmentChecklistDraft(models.Model):
    """Mutable single draft. Its asset key reserves the first checklist for that asset."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    asset_id = IdentityIDField()
    checklist_id = IdentityIDField(null=True)
    source_version_id = IdentityIDField(null=True)
    revision = models.PositiveIntegerField()
    items = models.JSONField(default=list)
    removed_item_ids = models.JSONField(default=list)
    removed_draft_item_ids = models.JSONField(default=list)
    # The schedule that a copy brings (EQC-6), published with the first version. JSON as the items.
    schedule = models.JSONField(null=True)
    recorded_at = models.DateTimeField()
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "equipment_checklist_draft"
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "asset_id"), name="eq_chk_draft_org_asset"
            ),
            models.UniqueConstraint(fields=("organization", "id"), name="eq_chk_draft_org_id"),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="eq_chk_draft_rev"),
            models.CheckConstraint(
                condition=(
                    models.Q(checklist_id__isnull=True, source_version_id__isnull=True)
                    | models.Q(checklist_id__isnull=False, source_version_id__isnull=False)
                ),
                name="eq_chk_draft_source",
            ),
            # A checklist in use has its own schedule, which a draft of it does not change.
            models.CheckConstraint(
                condition=models.Q(schedule__isnull=True) | models.Q(checklist_id__isnull=True),
                name="eq_chk_draft_schedule",
            ),
        ]

    def __str__(self):
        return str(self.pk)


class EquipmentChecklistVersion(models.Model):
    """An immutable checklist version and its effective instant."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    checklist_id = IdentityIDField()
    asset_id = IdentityIDField()
    revision = models.PositiveIntegerField()
    effective_at = models.DateTimeField()
    recorded_at = models.DateTimeField()
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "equipment_checklist_version"
        constraints = [
            models.UniqueConstraint(fields=("organization", "id"), name="eq_chk_ver_org_id"),
            models.UniqueConstraint(
                fields=("organization", "id", "checklist_id", "asset_id"),
                name="eq_chk_ver_parent_pin",
            ),
            models.UniqueConstraint(
                fields=("organization", "checklist_id", "revision"), name="eq_chk_ver_rev"
            ),
            models.UniqueConstraint(
                fields=("organization", "checklist_id", "effective_at"),
                name="eq_chk_ver_effective",
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="eq_chk_ver_rev_pos"),
            models.CheckConstraint(
                condition=models.Q(effective_at__gte=models.F("recorded_at")),
                name="eq_chk_ver_effective_after_publish",
            ),
        ]

    def __str__(self):
        return str(self.pk)


class EquipmentChecklistVersionPublication(models.Model):
    """The point at which a version becomes visible and its item list is frozen."""

    version_id = IdentityIDField(primary_key=True)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    checklist_id = IdentityIDField()
    asset_id = IdentityIDField()
    recorded_at = models.DateTimeField()
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "equipment_checklist_version_publication"
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "version_id", "checklist_id", "asset_id"),
                name="eq_chk_pub_version_pin",
            ),
        ]

    def __str__(self):
        return str(self.pk)


class EquipmentChecklistVersionItem(models.Model):
    """An item's immutable contents and position in one published version."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    version_id = IdentityIDField()
    checklist_id = IdentityIDField()
    item_id = IdentityIDField()
    asset_id = IdentityIDField()
    position = models.PositiveIntegerField()
    name = models.CharField(max_length=MAX_ITEM_NAME)
    instructions = models.CharField(max_length=MAX_ITEM_INSTRUCTIONS, blank=True, default="")
    kind = models.CharField(max_length=20)
    expected_count = models.PositiveIntegerField(null=True)
    count_unit = models.CharField(max_length=MAX_UNIT_LENGTH, null=True)  # noqa: DJ001
    measurement_unit = models.CharField(max_length=MAX_UNIT_LENGTH, null=True)  # noqa: DJ001
    measurement_min = models.DecimalField(max_digits=12, decimal_places=3, null=True)
    measurement_max = models.DecimalField(max_digits=12, decimal_places=3, null=True)

    class Meta:
        db_table = "equipment_checklist_version_item"
        constraints = [
            models.UniqueConstraint(fields=("organization", "id"), name="eq_chk_vi_org_id"),
            models.UniqueConstraint(
                fields=("organization", "version_id", "item_id", "asset_id"),
                name="eq_chk_vi_item_pin",
            ),
            models.UniqueConstraint(
                fields=("organization", "version_id", "position"), name="eq_chk_vi_position"
            ),
            models.UniqueConstraint(
                fields=("organization", "id", "asset_id"), name="eq_chk_vi_asset_pin"
            ),
            models.CheckConstraint(condition=models.Q(kind__in=ITEM_KINDS), name="eq_chk_vi_kind"),
            models.CheckConstraint(
                condition=models.Q(position__gte=1), name="eq_chk_vi_position_pos"
            ),
            models.CheckConstraint(condition=non_blank("name"), name="eq_chk_vi_name"),
            models.CheckConstraint(
                condition=models.Q(measurement_min__isnull=True)
                | models.Q(measurement_max__isnull=True)
                | models.Q(measurement_min__lte=models.F("measurement_max")),
                name="eq_chk_vi_measure_range",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(
                        kind="condition",
                        expected_count__isnull=True,
                        count_unit__isnull=True,
                        measurement_unit__isnull=True,
                        measurement_min__isnull=True,
                        measurement_max__isnull=True,
                    )
                    | models.Q(
                        kind="count",
                        expected_count__isnull=False,
                        count_unit__isnull=False,
                        measurement_unit__isnull=True,
                        measurement_min__isnull=True,
                        measurement_max__isnull=True,
                    )
                    | models.Q(
                        kind="measurement",
                        expected_count__isnull=True,
                        count_unit__isnull=True,
                        measurement_unit__isnull=False,
                    )
                    | models.Q(
                        kind="expiration_date",
                        expected_count__isnull=True,
                        count_unit__isnull=True,
                        measurement_unit__isnull=True,
                        measurement_min__isnull=True,
                        measurement_max__isnull=True,
                    )
                ),
                name="eq_chk_vi_kind_fields",
            ),
        ]

    def __str__(self):
        return str(self.pk)


def _schedule_fields():
    """An ended schedule keeps nothing; a set one has exactly its own repetition's fields."""
    q = models.Q
    empty = {f"{name}__isnull": True for name in SCHEDULE_FIELDS}
    common = {
        f"{name}__isnull": False
        for name in ("first_date", "due_time", "window_seconds", "grace_seconds", "zone")
    }
    no_days, no_number = {"weekdays__isnull": True}, {"every__isnull": True}

    def number(most):
        return {"every__isnull": False, "every__gte": 1, "every__lte": most, **no_days}

    repeats = (
        q(repeat="daily", **no_days, **no_number)
        | q(
            repeat="days_of_week",
            weekdays__isnull=False,
            weekdays__gte=1,
            weekdays__lte=ALL_WEEKDAYS,
            **no_number,
        )
        | q(repeat="days", **number(MAX_EVERY["days"]))
        | q(repeat="months", **number(MAX_EVERY["months"]))
    )
    limits = q(
        first_date__gte=FIRST_DATES[0],
        first_date__lte=FIRST_DATES[1],
        window_seconds__lte=MAX_SECONDS,
        grace_seconds__lte=MAX_SECONDS,
    )
    is_set = q(event="SET", repeat__isnull=False, reason__isnull=True, **common)
    return (is_set & repeats & limits) | q(event="ENDED", reason__isnull=False, **empty)


class EquipmentCheckSchedule(models.Model):
    """One revision of the schedule of an asset's checklist (EQC-8): set, or ended.

    A checklist has one line of revisions, each in force from ``effective_at`` until the next one.
    ``zone`` is the agency's when the revision was written: its due times keep that local time.
    ``weekdays`` has a bit for each day, Monday the lowest. A change of that zone writes a revision
    of its own (TIME-5), which no user made, at the change's instant even when it is applied later.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    checklist_id = IdentityIDField()
    asset_id = IdentityIDField()
    revision = models.PositiveIntegerField()
    prior_id = IdentityIDField(null=True)
    event = models.CharField(max_length=10)
    repeat = models.CharField(max_length=20, null=True)  # noqa: DJ001 (none when ended)
    weekdays = models.PositiveSmallIntegerField(null=True)
    every = models.PositiveIntegerField(null=True)
    first_date = models.DateField(null=True)
    due_time = models.TimeField(null=True)
    window_seconds = models.PositiveIntegerField(null=True)
    grace_seconds = models.PositiveIntegerField(null=True)
    zone = models.CharField(max_length=100, null=True)  # noqa: DJ001 (none when ended)
    effective_at = models.DateTimeField()
    reason = models.CharField(max_length=2_000, null=True)  # noqa: DJ001 (none when set)
    recorded_at = models.DateTimeField()
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "equipment_check_schedule"
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "checklist_id", "revision"), name="eq_sch_revision"
            ),
            # A later record pins a revision of its own asset and checklist (issue #838).
            models.UniqueConstraint(
                fields=("organization", "id", "asset_id"), name="eq_sch_asset_pin"
            ),
            models.UniqueConstraint(
                fields=("organization", "id", "checklist_id"), name="eq_sch_checklist_pin"
            ),
            models.CheckConstraint(
                condition=models.Q(revision=1, prior_id__isnull=True, event="SET")
                | models.Q(revision__gt=1, prior_id__isnull=False),
                name="eq_sch_order",
            ),
            models.CheckConstraint(
                condition=models.Q(effective_at__gte=models.F("recorded_at"))
                | models.Q(actor_user__isnull=True, event="SET"),
                name="eq_sch_effective",
            ),
            models.CheckConstraint(condition=_schedule_fields(), name="eq_sch_fields"),
            models.CheckConstraint(
                condition=models.Q(reason__isnull=True) | non_blank("reason"),
                name="eq_sch_reason",
            ),
        ]

    def __str__(self):
        return str(self.pk)


class EquipmentCheckTemplate(models.Model):
    """One revision of a checklist template (EQC-6); ``template_key`` is the template.

    ``items`` are the items of a draft without an identity: nothing ever points at one.
    ``schedule`` has no first date, which is chosen when the template is applied.
    """

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    template_key = IdentityIDField()
    revision = models.PositiveIntegerField()
    name = models.CharField(max_length=MAX_ITEM_NAME)
    active = models.BooleanField()
    items = models.JSONField()
    schedule = models.JSONField(null=True)
    recorded_at = models.DateTimeField()
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")

    class Meta:
        db_table = "equipment_check_template"
        constraints = [
            models.UniqueConstraint(
                fields=("organization", "template_key", "revision"), name="eq_tpl_revision"
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="eq_tpl_revision_pos"),
            models.CheckConstraint(condition=non_blank("name"), name="eq_tpl_name"),
        ]

    def __str__(self):
        return f"{self.template_key}/{self.revision}"


class EquipmentCheckAlertEvent(models.Model):
    """What the daily email tells once: a check that became overdue, or a date (MAL-1, MAL-3)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    checklist_id = IdentityIDField()
    asset_id = IdentityIDField()
    # Of a check: the due time that it became overdue for.
    due_at = models.DateTimeField(null=True)
    # Of a date: its item, the date, and the warning interval that it reached; 0 once it passed.
    item_id = IdentityIDField(null=True)
    observed_date = models.DateField(null=True)
    days = models.PositiveIntegerField(null=True)
    # BASELINE is what happened while the agency did not have the module; it is not sent.
    outcome = models.CharField(max_length=10)
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "equipment_check_alert_event"
        constraints = [
            models.UniqueConstraint(fields=("organization", "id"), name="eq_alert_e_org_id"),
            models.UniqueConstraint(
                fields=("organization", "asset_id", "due_at"), name="eq_alert_e_due_once"
            ),
            models.UniqueConstraint(
                fields=("organization", "asset_id", "item_id", "observed_date", "days"),
                name="eq_alert_e_date_once",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    due_at__isnull=False,
                    item_id__isnull=True,
                    observed_date__isnull=True,
                    days__isnull=True,
                )
                | models.Q(
                    due_at__isnull=True,
                    item_id__isnull=False,
                    observed_date__isnull=False,
                    days__isnull=False,
                    days__lte=MAX_EXPIRY_DAYS,
                ),
                name="eq_alert_e_kind",
            ),
            models.CheckConstraint(
                condition=models.Q(outcome__in=("SENT", "BASELINE")), name="eq_alert_e_outcome"
            ),
        ]

    def __str__(self):
        return str(self.pk)


class EquipmentCheckAlert(models.Model):
    """One event told to one person, in the daily email (MAL-3)."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    event = models.ForeignKey(
        EquipmentCheckAlertEvent, on_delete=models.PROTECT, related_name="alerts"
    )
    recipient_user = models.ForeignKey(
        "cya_accounts.User", on_delete=models.PROTECT, related_name="+"
    )
    outbox = models.OneToOneField(
        "cya_notifications.NotificationOutbox", on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        db_table = "equipment_check_alert"
        constraints = [
            models.UniqueConstraint(fields=("organization", "id"), name="eq_alert_a_org_id"),
            models.UniqueConstraint(
                fields=("organization", "event", "recipient_user"), name="eq_alert_a_recipient"
            ),
        ]

    def __str__(self):
        return str(self.pk)
