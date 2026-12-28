"""Change maintenance grants, with a receipt and an audit record (SPEC 22.0.0 MAZ-1 to MAZ-3)."""

from cya.authorization.backend import canonical_id, load_state
from cya.authorization.guard import PermissionDenied, Principal, require_permission
from cya.authorization.locking import locked_identities
from cya.authorization.models import CustomRole
from cya.authorization.persistence import DatabaseRoleBackend, current_custom_role_ids, digest
from cya.authorization.policy import Role
from cya.core.audit_commands import Actor, CommandDenied, CommandRefused, Plan, run_command
from cya.maintenance.access import leaves_no_full_holder, module_groups, with_included
from cya.maintenance.models import GRANT_MODULES, GRANT_ROLES, MaintenanceGrant

ACTION = "manage_users_roles"
SET_COMMAND = "MAINTENANCE_GRANT_SET"


def _authorizer(organization_id, actor_id):
    backend = DatabaseRoleBackend()

    def authorize(_organization):
        # The organization lock serializes every role, user and grant change (MAZ-3).
        with locked_identities(organization_id, [actor_id], lock_organization=True) as (org, users):
            user = users[actor_id]
            roles = frozenset(
                Role.CREW if role == Role.EMT else role for role in load_state(backend, user).grants
            )
            actor = Actor(user=user, roles=tuple(sorted(role.value for role in roles)))
            principal = Principal(organization_id, actor_id, roles, user.active and org.active)
            try:
                require_permission(principal, organization_id, ACTION)
            except PermissionDenied:
                raise CommandDenied(actor) from None
            return actor

    return authorize


def _role_filter(role_id):
    return {"built_in_role": role_id} if role_id in GRANT_ROLES else {"custom_role_id": role_id}


def _latest(organization_id, module, role_id):
    """{group: the role's newest revision}."""
    rows = MaintenanceGrant.objects.filter(
        organization_id=organization_id, module=module, **_role_filter(role_id)
    ).order_by("revision")
    known = module_groups(module)
    return {row.group: row for row in rows if row.group in known}


def _group_set(module, values):
    values = list(values)
    if len(set(values)) != len(values) or not set(values) <= set(module_groups(module)):
        raise CommandRefused("INVALID_GRANT")
    return set(values)


def set_role_groups(
    *,
    module,
    role_id,
    expected_groups,
    groups,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    """Give a role exactly these permission groups of one module.

    One Save is one command with one receipt; each group it changes is a new revision. The groups
    that a chosen one includes are kept with it (MAZ-1). expected_groups are the groups the page showed:
    if the role has others now, the Save is refused instead of applying a stale selection.
    """
    for value in (organization_id, actor_id):
        canonical_id(value)
    if module not in GRANT_MODULES:
        raise CommandRefused("INVALID_GRANT")
    expected = _group_set(module, expected_groups)
    wanted = set(with_included(_group_set(module, groups)))
    if role_id not in GRANT_ROLES:
        canonical_id(role_id)
    request = {
        "module": module,
        "role_id": role_id,
        "expected_groups": sorted(expected),
        "groups": sorted(wanted),
    }

    def prepare(_actor):
        if (
            role_id not in GRANT_ROLES
            and not CustomRole.objects.select_for_update()
            .filter(organization_id=organization_id, pk=role_id, active=True)
            .exists()
        ):
            raise CommandRefused("CUSTOM_ROLE_NOT_FOUND")
        latest = _latest(organization_id, module, role_id)
        current = {group for group, row in latest.items() if row.effect == "ALLOW"}
        if current != expected:
            raise CommandRefused("STALE_GROUPS")
        if current == wanted:
            raise CommandRefused("NO_CHANGE")
        if current - wanted and leaves_no_full_holder(
            organization_id, grant_change=(module, role_id, wanted)
        ):
            raise CommandRefused("LAST_MAINTENANCE_ACCESS")

        def apply(receipt, actor):
            for group in (g for g in module_groups(module) if g in current ^ wanted):
                prior = latest.get(group)
                MaintenanceGrant.objects.create(
                    organization_id=organization_id,
                    module=module,
                    group=group,
                    **_role_filter(role_id),
                    effect="ALLOW" if group in wanted else "NONE",
                    revision=prior.revision + 1 if prior else 1,
                    prior_grant=prior,
                    command=receipt,
                    actor_user=actor.user,
                    actor_roles_at_time=list(actor.roles),
                    actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
                    recorded_at=receipt.recorded_at,
                )

        def values(held):
            return {"module": module, "role_id": role_id, "groups": sorted(held)}

        return Plan(
            response_body={"code": SET_COMMAND, **values(wanted)},
            apply=apply,
            prior_snapshot={"schema_version": 1, "values": values(current)},
            new_snapshot={"schema_version": 1, "values": values(wanted)},
        )

    # Refused while the agency does not have the module (AC-57(3)).
    prepare.cya_module = module
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=SET_COMMAND,
        request_digest=digest(request),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(organization_id, actor_id),
        prepare=prepare,
    )
