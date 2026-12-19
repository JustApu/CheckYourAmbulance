"""One-time IAZ-7 root grants, prepared before the routing subscription is recorded."""

from cya.accounts.fields import new_id
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, CommandRefused, Plan, run_command
from cya.core.models import CommandReceipt
from cya.routing import registries
from tools.command_identity import worker_operation_id

SERVICE = "inventory.access.bootstrap"
COMMAND = "INVENTORY_ACCESS_BOOTSTRAP"
JOB_KEY = '["first-inventory-subscription"]'


def _grant_definition():
    hook = registries.registered_hooks("ROLE_BOOTSTRAP").get(
        "inventory_access_grant_definition"
    )
    return hook() if hook is not None else None


def bootstrap_inventory_access(organization_id):
    """Append the approved Administrator root grants exactly once in the tenant database.

    This lives in cya.authorization so run_command treats the bootstrap as CORE. The caller must
    use the tenant connection and record the routing subscription only after this commits.
    """
    grant_definition = _grant_definition()
    if grant_definition is None:
        return None
    grant_model, grant_permissions = grant_definition
    operation_id = str(worker_operation_id(organization_id, SERVICE, COMMAND, JOB_KEY))
    actor = Actor(service_identity=SERVICE, job_key=JOB_KEY)

    def authorize(_organization):
        from cya.accounts.models import Organization

        Organization.objects.select_for_update().get(pk=organization_id)
        return actor

    def prepare(_actor):
        if grant_model.objects.filter(organization_id=organization_id).exists():
            raise CommandRefused("INVENTORY_GRANTS_ALREADY_EXIST")
        grant_ids = [str(new_id()) for _ in grant_permissions]

        def apply(receipt, _current_actor):
            grant_model.objects.bulk_create(
                [
                    grant_model(
                        id=grant_id,
                        organization_id=organization_id,
                        built_in_role="ADMINISTRATOR",
                        custom_role=None,
                        location=None,
                        permission=permission,
                        effect="ALLOW",
                        revision=1,
                        prior_grant=None,
                        command=receipt,
                        actor_user=None,
                        actor_roles_at_time=[],
                        actor_custom_roles_at_time=[],
                        recorded_at=receipt.recorded_at,
                    )
                    for grant_id, permission in zip(grant_ids, grant_permissions, strict=True)
                ]
            )

        return Plan(
            response_body={"code": COMMAND, "grants_created": len(grant_ids)},
            apply=apply,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "role": "ADMINISTRATOR",
                    "location_id": None,
                    "permissions": list(grant_permissions),
                },
            },
        )

    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=COMMAND,
        request_digest=digest({"agency_id": organization_id, "purpose": JOB_KEY}),
        correlation_id=operation_id,
        request_attempt_id=str(new_id()),
        authorize=authorize,
        prepare=prepare,
    )


def inventory_access_bootstrap_pending(organization_id):
    """Whether the one-time IAZ-7 backfill has not recorded a successful receipt."""
    if _grant_definition() is None:
        return False
    operation_id = str(worker_operation_id(organization_id, SERVICE, COMMAND, JOB_KEY))
    return not CommandReceipt.objects.filter(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=COMMAND,
        response_status__lt=400,
    ).exists()


def ensure_inventory_access_bootstrap(organization_id):
    """Backfill the IAZ-7 baseline for a subscriber created before this bootstrap existed."""
    if not inventory_access_bootstrap_pending(organization_id):
        return None
    return bootstrap_inventory_access(organization_id)
