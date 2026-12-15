"""Receipt-linked, append-only role history (contracts section 2)."""

from django.db import models

from cya.accounts.fields import IdentityIDField, new_id


class RoleGrant(models.Model):
    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    user = models.ForeignKey(
        "cya_accounts.User", on_delete=models.PROTECT, related_name="role_events"
    )
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey(
        "cya_accounts.User", null=True, on_delete=models.PROTECT, related_name="role_changes"
    )
    actor_roles_at_time = models.JSONField(default=list)
    recorded_at = models.DateTimeField()
    sequence = models.PositiveBigIntegerField()
    role = models.CharField(max_length=30)
    action = models.CharField(max_length=6)
    prior_grant = models.ForeignKey("self", null=True, on_delete=models.PROTECT)

    class Meta:
        db_table = "role_grant"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="role_org_id"),
            models.UniqueConstraint(fields=["user", "sequence"], name="role_user_sequence"),
            models.UniqueConstraint(fields=["prior_grant"], name="role_one_revoke"),
            models.CheckConstraint(
                condition=models.Q(
                    role__in=[
                        "CREW",
                        "EMT",
                        "SUPERVISOR",
                        "SUPPLY_OFFICER",
                        "VEHICLE_OFFICER",
                        "ADMINISTRATOR",
                    ]
                ),
                name="role_known",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(action="GRANT", prior_grant__isnull=True)
                    | models.Q(action="REVOKE", prior_grant__isnull=False)
                ),
                name="role_action_prior",
            ),
            models.CheckConstraint(
                condition=models.Q(sequence__gt=0), name="role_positive_sequence"
            ),
        ]

    def __str__(self):
        return f"RoleGrant {self.pk}"


class CustomRole(models.Model):
    """Mutable custom Inventory role identity; CustomRoleEvent holds its full history."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    name = models.CharField(max_length=100)
    active = models.BooleanField(default=True)
    revision = models.PositiveBigIntegerField(default=1)

    class Meta:
        db_table = "custom_role"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="custom_role_org_id"),
            models.UniqueConstraint(fields=["organization", "name"], name="custom_role_name"),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="custom_role_name_nonblank"
            ),
            models.CheckConstraint(
                condition=models.Q(revision__gte=1), name="custom_role_revision"
            ),
        ]

    def __str__(self):
        return f"CustomRole {self.name} ({self.pk})"


class CustomRoleEvent(models.Model):
    """Immutable create, rename and retire history for a custom role."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    custom_role = models.ForeignKey(CustomRole, on_delete=models.PROTECT, related_name="events")
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey("cya_accounts.User", on_delete=models.PROTECT, related_name="+")
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    event_type = models.CharField(max_length=8)
    name = models.CharField(max_length=100)
    active = models.BooleanField()
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "custom_role_event"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="custom_role_evt_org_id"),
            models.UniqueConstraint(fields=["custom_role", "sequence"], name="custom_role_evt_seq"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="custom_role_evt_seq_min"
            ),
            models.CheckConstraint(
                condition=models.Q(event_type__in=["CREATED", "RENAMED", "RETIRED"]),
                name="custom_role_evt_type",
            ),
            models.CheckConstraint(
                condition=models.Q(name__regex=r"\S"), name="custom_role_evt_name"
            ),
        ]

    def __str__(self):
        return f"CustomRoleEvent {self.event_type} ({self.pk})"


class CustomRoleAssignment(models.Model):
    """Receipt-linked, append-only custom role membership history."""

    id = IdentityIDField(primary_key=True, default=new_id, editable=False)
    organization = models.ForeignKey("cya_accounts.Organization", on_delete=models.PROTECT)
    custom_role = models.ForeignKey(
        CustomRole, on_delete=models.PROTECT, related_name="assignments"
    )
    user = models.ForeignKey(
        "cya_accounts.User", on_delete=models.PROTECT, related_name="custom_role_events"
    )
    command = models.ForeignKey("cya_core.CommandReceipt", on_delete=models.PROTECT)
    actor_user = models.ForeignKey(
        "cya_accounts.User", on_delete=models.PROTECT, related_name="custom_role_changes"
    )
    actor_roles_at_time = models.JSONField(default=list)
    actor_custom_roles_at_time = models.JSONField(default=list)
    sequence = models.PositiveBigIntegerField()
    action = models.CharField(max_length=6)
    prior_grant = models.ForeignKey("self", null=True, on_delete=models.PROTECT)
    recorded_at = models.DateTimeField()

    class Meta:
        db_table = "custom_role_assignment"
        constraints = [
            models.UniqueConstraint(fields=["organization", "id"], name="custom_assign_org_id"),
            models.UniqueConstraint(
                fields=["user", "custom_role", "sequence"], name="custom_assign_seq"
            ),
            models.UniqueConstraint(fields=["prior_grant"], name="custom_assign_one_revoke"),
            models.CheckConstraint(
                condition=models.Q(sequence__gte=1), name="custom_assign_seq_min"
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(action="GRANT", prior_grant__isnull=True)
                    | models.Q(action="REVOKE", prior_grant__isnull=False)
                ),
                name="custom_assign_action_prior",
            ),
        ]

    def __str__(self):
        return f"CustomRoleAssignment {self.action} ({self.pk})"
