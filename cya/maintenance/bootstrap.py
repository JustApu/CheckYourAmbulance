"""The starting grants of a maintenance module (SPEC 22.0.0 MAZ-2, issues #806, #832 and #845).

Recorded once per agency and module, in the agency's database, before the routing database
records the subscription. An agency that had Equipment maintenance before equipment checks gets
their two groups once as well. An Administrator's later changes are never undone: a replay writes
nothing, and a group that already has a history is left alone.
"""

from collections import defaultdict

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.models import CustomRole
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, Plan, run_command
from cya.maintenance.access import (
    CHECK_GROUPS,
    current_grants,
    module_groups,
    role_filter,
    with_included,
)
from cya.maintenance.check_gate import equipment_checks_open
from cya.maintenance.models import MaintenanceGrant
from cya.routing.modules import CORE, EQUIPMENT_MAINTENANCE, VEHICLE_MAINTENANCE
from tools.command_identity import worker_operation_id

SERVICE = "maintenance.access.bootstrap"
COMMAND = "MAINTENANCE_ACCESS_BOOTSTRAP"

# The MAZ-2 table. Administrators start with every group.
STARTING_GRANTS = {
    VEHICLE_MAINTENANCE: {
        "VEHICLE_OFFICER": ("view", "record_work", "manage_rules"),
        "SUPERVISOR": ("view",),
    },
    EQUIPMENT_MAINTENANCE: {
        "SUPERVISOR": ("view", "check_equipment", "manage_checks"),
        "VEHICLE_OFFICER": ("check_equipment",),
        "SUPPLY_OFFICER": ("check_equipment",),
        "CREW": ("check_equipment",),
    },
}


def starting_grants(module):
    """((role, group), ...) in a stable order, of the groups that the module has now."""
    known = module_groups(module)
    roles = {"ADMINISTRATOR": known, **STARTING_GRANTS[module]}
    return tuple(
        (role, group) for role, groups in roles.items() for group in groups if group in known
    )


def bootstrap_maintenance_access(organization_id, module):
    """The starting grants of a module when an agency first subscribes to it."""
    return _grant_once(
        organization_id, module, "first-subscription", lambda: starting_grants(module)
    )


def grant_check_groups(organization_id):
    """*Check equipment* and *manage checks* for an agency that had the module before them (MAZ-2).

    They go to the roles that a new subscriber's agency gives them to, and to any other role that
    holds every other group of the module now, so that somebody still holds them all (MAZ-3). None
    while equipment checks are closed: nothing is recorded then, because a receipt would keep the
    grants from being given once they open.
    """
    if not equipment_checks_open():
        return None
    return _grant_once(
        organization_id,
        EQUIPMENT_MAINTENANCE,
        "equipment-checks-opened",
        lambda: _check_groups(organization_id),
    )


def _check_groups(organization_id):
    module = EQUIPMENT_MAINTENANCE
    known = module_groups(module)
    groups = [group for group in known if group in CHECK_GROUPS]
    held = defaultdict(set)
    for group, roles in current_grants(organization_id, module).items():
        for role in roles:
            held[role].add(group)
    retired = {
        str(pk)
        for pk in CustomRole.objects.filter(
            organization_id=organization_id, active=False
        ).values_list("pk", flat=True)
    }
    every_other = set(known) - CHECK_GROUPS
    also = sorted(
        role
        for role, its_groups in held.items()
        if role not in retired and every_other <= with_included(its_groups)
    )
    pairs = [pair for pair in starting_grants(module) if pair[1] in CHECK_GROUPS]
    return tuple(dict.fromkeys([*pairs, *((role, group) for role in also for group in groups)]))


def _grant_once(organization_id, module, occasion, wanted):
    """Give the grants that ``wanted`` returns, read under the lock, in one command per occasion."""
    job_key = f'["{occasion}","{module}"]'
    operation_id = str(worker_operation_id(organization_id, SERVICE, COMMAND, job_key))
    actor = Actor(service_identity=SERVICE, job_key=job_key)

    def authorize(_organization):
        # The lock that every change of a role or a grant takes (MAZ-3).
        Organization.objects.select_for_update().get(pk=organization_id)
        return actor

    def prepare(_actor):
        known = {
            (built_in or str(custom), group)
            for built_in, custom, group in MaintenanceGrant.objects.filter(
                organization_id=organization_id, module=module
            ).values_list("built_in_role", "custom_role_id", "group")
        }
        missing = [pair for pair in wanted() if pair not in known]

        def apply(receipt, _current_actor):
            for role, group in missing:
                MaintenanceGrant.objects.create(
                    organization_id=organization_id,
                    module=module,
                    group=group,
                    **role_filter(role),
                    effect="ALLOW",
                    revision=1,
                    command=receipt,
                    recorded_at=receipt.recorded_at,
                )

        return Plan(
            response_body={"code": COMMAND, "module": module, "grants_created": len(missing)},
            apply=apply,
            new_snapshot={
                "schema_version": 1,
                "values": {"module": module, "grants": [list(pair) for pair in missing]},
            },
        )

    # Runs before the agency has the module, so it is a core command.
    prepare.cya_module = CORE
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=COMMAND,
        request_digest=digest({"agency_id": organization_id, "purpose": job_key}),
        correlation_id=operation_id,
        request_attempt_id=str(new_id()),
        authorize=authorize,
        prepare=prepare,
    )
