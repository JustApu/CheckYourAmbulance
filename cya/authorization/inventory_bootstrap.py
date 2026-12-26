"""One-time IAZ-7 root grants, prepared before the routing subscription is recorded."""

from cya.accounts.fields import new_id
from cya.authorization.persistence import digest
from cya.core.audit_commands import Actor, Plan, run_command
from cya.core.models import CommandReceipt
from cya.routing import registries
from tools.command_identity import worker_operation_id

SERVICE = "inventory.access.bootstrap"
COMMAND = "INVENTORY_ACCESS_BOOTSTRAP"
JOB_KEY = '["first-inventory-subscription"]'
# SPEC 19.0.0 MAZ-5: suppliers belong to every module that uses them, and catalog management is
# the permission to change them, so a maintenance module brings that one grant.
MAINTENANCE_JOB_KEY = '["first-maintenance-subscription"]'
SUPPLIER_PERMISSION = "catalog"


def _grant_definition():
    hook = registries.registered_hooks("ROLE_BOOTSTRAP").get("inventory_access_grant_definition")
    return hook() if hook is not None else None


def bootstrap_inventory_access(organization_id):
    """Append the approved Administrator root grants exactly once in the tenant database.

    This lives in cya.authorization so run_command treats the bootstrap as CORE. The caller must
    use the tenant connection and record the routing subscription only after this commits.
    """
    return _bootstrap(organization_id, JOB_KEY)


def bootstrap_supplier_access(organization_id):
    """MAZ-5: catalog management for Administrators when a maintenance module comes first."""
    return _bootstrap(organization_id, MAINTENANCE_JOB_KEY, only=SUPPLIER_PERMISSION)


def _bootstrap(organization_id, job_key, only=None):
    grant_definition = _grant_definition()
    if grant_definition is None:
        return None
    grant_model, grant_permissions = grant_definition
    if only is not None:
        if only not in grant_permissions:
            raise ValueError(f"{only} is not a starting grant")
        grant_permissions = (only,)
    operation_id = str(worker_operation_id(organization_id, SERVICE, COMMAND, job_key))
    actor = Actor(service_identity=SERVICE, job_key=job_key)

    def authorize(_organization):
        from cya.accounts.models import Organization

        Organization.objects.select_for_update().get(pk=organization_id)
        return actor

    def prepare(_actor):
        # A maintenance module may have brought one of them earlier (MAZ-5). A grant with any
        # history is left as it is, so an Administrator's change is never undone.
        known = set(
            grant_model.objects.filter(
                organization_id=organization_id,
                built_in_role="ADMINISTRATOR",
                location__isnull=True,
            ).values_list("permission", flat=True)
        )
        missing = [permission for permission in grant_permissions if permission not in known]

        def apply(receipt, _current_actor):
            grant_model.objects.bulk_create(
                [
                    grant_model(
                        id=str(new_id()),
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
                    for permission in missing
                ]
            )

        return Plan(
            response_body={"code": COMMAND, "grants_created": len(missing)},
            apply=apply,
            new_snapshot={
                "schema_version": 1,
                "values": {
                    "role": "ADMINISTRATOR",
                    "location_id": None,
                    "permissions": missing,
                },
            },
        )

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
