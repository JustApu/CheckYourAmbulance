"""Inventory storage places (SPEC 10.4 STO-1..STO-4, issue #578).

Location is the current projection; LocationEvent is its append-only, receipt-linked history.
Writers use cya.inventory.commands so the projection and history commit together.
"""

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id

LOCATION_KINDS = ("ORDINARY", "QUARANTINE", "IN_TRANSIT")
LOCATION_STATES = ("ACTIVE", "RETIRED")
LOCATION_EVENT_TYPES = ("CREATED", "RENAMED", "MOVED", "RETIRED", "RESTORED")


def organization_fk():
    return models.ForeignKey(
        "cya_accounts.Organization", on_delete=models.PROTECT, related_name="+"
    )


class StorageLocation(models.Model):
    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = organization_fk()
    parent = models.ForeignKey(
        "self", null=True, on_delete=models.PROTECT, related_name="children"
    )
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
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="storage_loc_name"
            ),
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
    actor_user = models.ForeignKey(
        "cya_accounts.User", on_delete=models.PROTECT, related_name="+"
    )
    actor_roles_at_time = models.JSONField(default=list)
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
                condition=models.Q(
                    event_type__in=LOCATION_EVENT_TYPES
                ),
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
