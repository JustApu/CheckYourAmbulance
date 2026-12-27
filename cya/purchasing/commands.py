"""How every Purchasing change runs: one command, one receipt, one audit record (PUR-4)."""

from cya.authorization.backend import load_state
from cya.authorization.locking import locked_identities
from cya.authorization.persistence import DatabaseRoleBackend, current_custom_role_ids, digest
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, run_command
from cya.purchasing.access import has_group
from cya.routing.modules import PURCHASING


class PurchasingRefused(CommandRefused):
    """A refusal a page can place: the field it is about, if there is one."""

    def __init__(self, reason_code, field=None):
        super().__init__(reason_code)
        self.field = field


def _authorizer(organization_id, actor_id, group, agency_lock):
    backend = DatabaseRoleBackend()

    def authorize(_organization):
        # Roles, grants and lists change under the agency's exclusive lock. A command that only
        # reads them takes it in share mode, so what it checked stays true until it commits.
        with locked_identities(
            organization_id,
            [actor_id],
            lock_organization=agency_lock,
            share_organization=not agency_lock,
        ) as (_org, users):
            user = users[actor_id]
            roles = {
                Role.CREW if role == Role.EMT else role for role in load_state(backend, user).grants
            }
            actor = Actor(user=user, roles=tuple(sorted(role.value for role in roles)))
            if not has_group(user, group):
                raise CommandDenied(actor)
            return actor

    return authorize


def run(command_type, request, prepare, *, group, agency_lock, context):
    # Refused while the agency does not have the module (AC-63(2)).
    prepare.cya_module = PURCHASING
    return run_command(
        organization_id=context["organization_id"],
        operation_id=context["operation_id"],
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=_authorizer(context["organization_id"], context["actor_id"], group, agency_lock),
        prepare=prepare,
    )


def evidence(receipt, actor):
    """The receipt, actor and time of an ``Evidence`` row."""
    return {
        "organization_id": receipt.organization_id,
        "command": receipt,
        "actor_user": actor.user,
        "actor_roles_at_time": list(actor.roles),
        "recorded_at": receipt.recorded_at,
    }


def custom_roles(actor):
    return sorted(current_custom_role_ids(actor.user))


def snapshot(values):
    return {"schema_version": 1, "values": values}
