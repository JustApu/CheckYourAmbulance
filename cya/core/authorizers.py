"""Run-command authorization shared by every module's audited commands (SPEC 3.3)."""

from cya.authorization.backend import load_state
from cya.authorization.guard import PermissionDenied, Principal, require_permission
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, CommandDenied


def authorizer(
    organization_id,
    actor_id,
    action,
    *,
    lock_organization=False,
    share_organization=False,
):
    """Run-command authorization: the actor must be allowed `action` (SPEC 3.3).

    There is no default action: every caller names the one its command needs.
    lock_organization takes the organization row lock first, before the actor's, for commands
    whose rules span the organization.
    """
    backend = DatabaseRoleBackend()

    def authorize(_org):
        with locked_identities(
            organization_id,
            [actor_id],
            lock_organization=lock_organization,
            share_organization=share_organization,
        ) as (
            current_org,
            users,
        ):
            user = users[actor_id]
            roles = frozenset(
                Role.CREW if r == Role.EMT else r for r in load_state(backend, user).grants
            )
            actor = Actor(user=user, roles=tuple(sorted(r.value for r in roles)))
            principal = Principal(
                organization_id, actor_id, roles, user.active and current_org.active
            )
            try:
                require_permission(principal, organization_id, action)
            except PermissionDenied:
                raise CommandDenied(actor) from None
            return actor

    return authorize
