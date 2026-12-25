"""Audited, per-user Inventory dashboard layouts (SPEC 10.12 IRP-2, issue #603)."""

from cya.accounts.fields import new_id
from cya.accounts.models import User
from cya.authorization.backend import load_state
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend, digest
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, Plan, run_command
from cya.inventory.dashboard import validate_positioned_layout
from cya.inventory.models import InventoryDashboardPreference

COMMAND = "SAVE_INVENTORY_DASHBOARD"


def get_layout(organization_id, user_id):
    """Return the saved presentation layout, or ``None`` for the permission-based default."""
    row = InventoryDashboardPreference.objects.filter(
        organization_id=organization_id, user_id=user_id
    ).first()
    return None if row is None else row.layout


def _authorize(organization_id, actor_id):
    backend = DatabaseRoleBackend()

    def authorize(_org):
        with locked_identities(organization_id, [actor_id], lock_organization=False) as (
            _current_org,
            users,
        ):
            user = users[actor_id]
            roles = frozenset(
                Role.CREW if role == Role.EMT else role for role in load_state(backend, user).grants
            )
            return Actor(user=user, roles=tuple(sorted(role.value for role in roles)))

    return authorize


def _snapshot(layout):
    return {"schema_version": 1, "values": {"layout": layout}}


def save_layout(*, organization_id, actor_id, permissions, positions, hidden, context):
    """Replace the actor's layout after validating it against current widget permissions."""
    layout = validate_positioned_layout(permissions, positions, hidden)
    wanted = {"layout": layout}
    operation_id = context["operation_id"]

    def build(actor):
        # Serializes simultaneous first saves and changes by the same user.
        User.objects.select_for_update().get(pk=actor.user.pk, organization_id=organization_id)
        prior = InventoryDashboardPreference.objects.filter(
            organization_id=organization_id, user_id=actor.user.pk
        ).first()
        prior_layout = None if prior is None else prior.layout

        def apply(receipt, current):
            if prior is None:
                InventoryDashboardPreference.objects.create(
                    id=new_id(),
                    organization_id=organization_id,
                    user_id=current.user.pk,
                    updated_at=receipt.recorded_at,
                    **wanted,
                )
            else:
                InventoryDashboardPreference.objects.filter(pk=prior.pk).update(
                    updated_at=receipt.recorded_at, **wanted
                )

        return Plan(
            response_body={"code": "INVENTORY_DASHBOARD_SAVED", **wanted},
            apply=apply,
            target_type="USER",
            target_id=str(actor.user.pk),
            prior_snapshot=None if prior_layout is None else _snapshot(prior_layout),
            new_snapshot=_snapshot(layout),
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=COMMAND,
        request_digest=digest(wanted),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=_authorize(organization_id, actor_id),
        prepare=build,
    )
