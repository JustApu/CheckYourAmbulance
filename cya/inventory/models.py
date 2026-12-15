"""Inventory storage places (SPEC 10.4 STO-1..STO-4, issue #578).

Location is the current projection; LocationEvent is its append-only, receipt-linked history.
Writers use cya.inventory.commands so the projection and history commit together.
"""

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id

LOCATION_KINDS = ("ORDINARY", "QUARANTINE", "IN_TRANSIT")
LOCATION_STATES = ("ACTIVE", "RETIRED")
LOCATION_EVENT_TYPES = ("CREATED", "RENAMED", "MOVED", "RETIRED", "RESTORED")
INVENTORY_GRANT_PERMISSIONS = (
    "view_stock",
    "withdraw",
    "manage_stock",
    "adjust",
    "manage_storage",
    "manage_access",
    "catalog",
    "financial_view",
    "financial_manage",
    "property",
    "directory",
    "inventory_settings",
    "backdate_beyond_window",
)
INVENTORY_ROOT_PERMISSIONS = ("catalog", "directory", "inventory_settings")
INVENTORY_GRANT_EFFECTS = ("ALLOW", "DENY", "NONE")
INVENTORY_BUILTIN_ROLES = (
    "CREW",
    "SUPERVISOR",
    "SUPPLY_OFFICER",
    "VEHICLE_OFFICER",
    "ADMINISTRATOR",
)


def organization_fk():
    return models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )


class StorageLocation(models.Model):
    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    parent = models.ForeignKey("self", null=True, on_delete=models.PROTECT, related_name="children")
    name = models.CharField(max_length=200)
    kind = models.CharField(max_length=20, default="ORDINARY")
    state = models.CharField(max_length=10, default="ACTIVE")

    class Meta:
        db_table = "storage_location"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="storage_loc_org_id"),
            models.UniqueConstraint(
                fields=["organization", "parent", "name"],
                name="storage_loc_sibling",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=LOCATION_KINDS), name="storage_loc_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(state__in=LOCATION_STATES), name="storage_loc_state"
            ),
            models.CheckConstraint(condition=models.Q(name__regex=r"\S"), name="storage_loc_name"),
        ]

    def __str__(self):
        return f"StorageLocation {self.name} ({self.pk})"


class StorageLocationEvent(models.Model):
    """One immutable action, with the complete post-action location state."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    location = models.ForeignKey(StorageLocation, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey(
        "cya_core.CommandReceipt", on_delete=models.PROTECT, related_name="+"
    )
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=12)
    name = models.CharField(max_length=200)
    parent_id_at_time = IdentityIDField(null=True)
    kind = models.CharField(max_length=20)
    state = models.CharField(max_length=10)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "storage_location_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="storage_evt_org_id"),
            models.UniqueConstraint(fields=["location", "sequence"], name="storage_evt_sequence"),
            models.CheckConstraint(condition=models.Q(sequence__gte=1), name="storage_evt_seq_min"),
            models.CheckConstraint(
                condition=models.Q(event_type__in=LOCATION_EVENT_TYPES),
                name="storage_evt_type",
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=LOCATION_KINDS), name="storage_evt_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(state__in=LOCATION_STATES), name="storage_evt_state"
            ),
        ]

    def __str__(self):
        return f"StorageLocationEvent {self.event_type} #{self.sequence} ({self.pk})"


class InventoryGrant(models.Model):
    """Append-only grant revisions; latest revision per role, permission and location is current."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    built_in_role = models.CharField(max_length=30, null=True)  # noqa: DJ001 (exclusive role FK)
    custom_role = models.ForeignKey(
        "cya_authorization.CustomRole",
        null=True,
        on_delete=models.PROTECT,
        related_name="inventory_grants",
    )
    location = models.ForeignKey(
        StorageLocation, null=True, on_delete=models.PROTECT, related_name="inventory_grants"
    )
    permission = models.CharField(max_length=32)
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
        db_table = "inventory_grant"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="inv_grant_org_id"),
            models.CheckConstraint(
                condition=(
                    models.Q(built_in_role__isnull=False, custom_role__isnull=True)
                    | models.Q(built_in_role__isnull=True, custom_role__isnull=False)
                ),
                name="inv_grant_one_role",
            ),
            models.CheckConstraint(
                condition=models.Q(built_in_role__in=INVENTORY_BUILTIN_ROLES)
                | models.Q(built_in_role__isnull=True),
                name="inv_grant_role",
            ),
            models.CheckConstraint(
                condition=models.Q(permission__in=INVENTORY_GRANT_PERMISSIONS),
                name="inv_grant_permission",
            ),
            models.CheckConstraint(
                condition=models.Q(effect__in=INVENTORY_GRANT_EFFECTS), name="inv_grant_effect"
            ),
            models.CheckConstraint(condition=models.Q(revision__gte=1), name="inv_grant_revision"),
            models.CheckConstraint(
                condition=(
                    models.Q(revision=1, prior_grant__isnull=True)
                    | models.Q(revision__gt=1, prior_grant__isnull=False)
                ),
                name="inv_grant_prior_revision",
            ),
            models.CheckConstraint(
                condition=models.Q(permission__in=INVENTORY_ROOT_PERMISSIONS, location__isnull=True)
                | ~models.Q(permission__in=INVENTORY_ROOT_PERMISSIONS),
                name="inv_grant_root_scope",
            ),
        ]

    def __str__(self):
        role = self.built_in_role or self.custom_role_id
        return f"InventoryGrant {role}/{self.permission}/{self.revision}"
