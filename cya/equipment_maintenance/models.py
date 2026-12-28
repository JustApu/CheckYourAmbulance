"""Asset-owned checklists, their drafts and immutable versions (SPEC §11.12 EQC-2 to EQC-5)."""

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id
from cya.core.fields import non_blank

ITEM_KINDS = ("condition", "count", "measurement", "expiration_date")
MAX_CHECKLIST_ITEMS = 100
MAX_ITEM_NAME = 200
MAX_ITEM_INSTRUCTIONS = 2_000
MAX_UNIT_LENGTH = 40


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
            models.CheckConstraint(
                condition=models.Q(kind__in=ITEM_KINDS), name="eq_chk_vi_kind"
            ),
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
