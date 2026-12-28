"""The starting grants of a maintenance module (SPEC 22.0.0 MAZ-2, issues #806 and #832).

Recorded once per agency and module, in the agency's database, before the routing database
records the subscription. An Administrator's later changes are never undone: a replay writes
nothing, and a group that already has a history is left alone.
"""

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, Plan, run_command
from cya.maintenance.access import module_groups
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
    wanted = starting_grants(module)
    job_key = f'["first-subscription","{module}"]'
    operation_id = str(worker_operation_id(organization_id, SERVICE, COMMAND, job_key))
    actor = Actor(service_identity=SERVICE, job_key=job_key)

    def authorize(_organization):
        Organization.objects.select_for_update().get(pk=organization_id)
        return actor

    def prepare(_actor):
        known = set(
            MaintenanceGrant.objects.filter(
                organization_id=organization_id, module=module, built_in_role__isnull=False
            ).values_list("built_in_role", "group")
        )
        missing = [pair for pair in wanted if pair not in known]

        def apply(receipt, _current_actor):
            for role, group in missing:
                MaintenanceGrant.objects.create(
                    organization_id=organization_id,
                    module=module,
                    group=group,
                    built_in_role=role,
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
