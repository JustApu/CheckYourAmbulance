"""Records of both maintenance modules (SPEC 19.0.0 §11, §18). Core owns them (TEN-7)."""

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id

GRANT_MODULES = ("vehicle_maintenance", "equipment_maintenance")
GRANT_ROLES = ("CREW", "SUPERVISOR", "SUPPLY_OFFICER", "VEHICLE_OFFICER", "ADMINISTRATOR")
GRANT_GROUPS = (
    "view",
    "record_work",
    "manage_rules",
    "costs",
    "contracts",
    "manage_equipment",
)
GRANT_EFFECTS = ("ALLOW", "NONE")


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
                condition=~models.Q(group="manage_equipment")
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
