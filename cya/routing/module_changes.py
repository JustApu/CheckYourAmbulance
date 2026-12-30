"""Subscribe an agency to a module or end a subscription, in the console (SPEC 16.0.0 TEN-7).

Only an active system administrator with no troubleshooting access open changes an agency's
modules (TEN-7: never during troubleshooting access), with a stated reason and a
one-time operation id. Each change records its routing audit event (copied to the agency's audit
log) and an append-only row in routing_agency_module_change, in one routing transaction; a
database trigger refuses a row without its event. An agency keeps at least one module, and a
module that is not available yet cannot be subscribed. Ending a subscription changes
none of the module's data. An identical retry returns the first change and makes no second one.
"""

from dataclasses import dataclass

from django.db import transaction

from cya.routing import troubleshoot
from cya.routing.audit import OperationConflict, RoutingActor, record_change, request_digest
from cya.routing.context import ROUTING_ALIAS, use_agency
from cya.routing.models import (
    MODULE_KEYS,
    MODULE_REASON_MAX,
    Agency,
    AgencyModuleChange,
    RoutingAuditEvent,
    SystemAdministrator,
)
from cya.routing.modules import (
    EQUIPMENT_MAINTENANCE,
    INVENTORY,
    VEHICLE_MAINTENANCE,
    subscribed_modules,
)
from cya.routing.provisioning import SUBSCRIBABLE_MODULES

MAX_REASON = MODULE_REASON_MAX


class ModuleChangeRefused(Exception):
    """A change that was not made; args[0] is its reason code."""


@dataclass(frozen=True)
class ModuleChange:
    module: str
    subscribed: bool
    modules: frozenset
    replayed: bool


def _check_actor(actor):
    if not isinstance(actor, RoutingActor) or actor.kind != "SYSTEM_ADMIN":
        raise ModuleChangeRefused("system_admin_actor_inactive")
    active = (
        SystemAdministrator.objects.using(ROUTING_ALIAS)
        .select_for_update()
        .filter(pk=actor.id, active=True)
        .exists()
    )
    if not active:
        raise ModuleChangeRefused("system_admin_actor_inactive")
    # Opening troubleshooting access locks the same row first, so none opens between this
    # check and the change. An expired access is recorded as ended and does not refuse.
    if troubleshoot.current_access(actor.id) is not None:
        raise ModuleChangeRefused("troubleshooting_access_open")


def _check_request(module, subscribed, reason):
    if module not in MODULE_KEYS:
        raise ModuleChangeRefused("invalid_module")
    if not isinstance(subscribed, bool):
        raise ModuleChangeRefused("invalid_change")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > MAX_REASON:
        raise ModuleChangeRefused("invalid_reason")
    if subscribed and module not in SUBSCRIBABLE_MODULES:
        raise ModuleChangeRefused("module_not_available")


def record_starting_grants(module, agency_id):
    """The grants a module starts with, in the selected agency's database, each recorded once."""
    from cya.authorization.inventory_bootstrap import (
        bootstrap_inventory_access,
        bootstrap_supplier_access,
    )

    if module == INVENTORY:
        bootstrap_inventory_access(agency_id)
    else:
        from cya.maintenance.bootstrap import bootstrap_maintenance_access, grant_check_groups

        bootstrap_maintenance_access(agency_id, module)
        if module == EQUIPMENT_MAINTENANCE:
            # An agency that comes back has its first grants from before equipment checks (MAZ-2).
            grant_check_groups(agency_id)
        bootstrap_supplier_access(agency_id)


def change_module(*, agency_id, module, subscribed, reason, actor, operation_id):
    """Subscribe the agency to the module (subscribed=True) or end it (False). Returns
    ModuleChange; raises ModuleChangeRefused with its reason code."""
    _check_request(module, subscribed, reason)
    reason = reason.strip()
    if module in (INVENTORY, VEHICLE_MAINTENANCE, EQUIPMENT_MAINTENANCE) and subscribed:
        # IAZ-7 and MAZ-2 grants live in the tenant DB while subscription history lives in routing.
        # Commit the idempotent grants first, with no routing transaction held; if the later
        # routing write fails, the extra grants remain harmless and a retry replays this receipt.
        with transaction.atomic(using=ROUTING_ALIAS):
            _check_actor(actor)
            bootstrap_agency = (
                Agency.objects.using(ROUTING_ALIAS)
                .filter(pk=agency_id, state=Agency.ACTIVE)
                .first()
            )
        if bootstrap_agency is None:
            raise ModuleChangeRefused("agency_not_active")
        action = AgencyModuleChange.SUBSCRIBE
        event_digest = request_digest(
            actor=actor,
            action=action,
            target=("agency", str(bootstrap_agency.pk)),
            agency=str(bootstrap_agency.pk),
            new={"module": module, "subscribed": subscribed, "reason": reason},
            outcome="SUCCEEDED",
            reason_code=None,
        )
        prior_event = (
            RoutingAuditEvent.objects.using(ROUTING_ALIAS).filter(operation_id=operation_id).first()
        )
        skip_bootstrap_for_conflict = (
            prior_event is not None and prior_event.request_digest != event_digest
        )
        if skip_bootstrap_for_conflict:
            # Let record_change report the operation-id conflict without tenant side effects.
            pass
        try:
            if not skip_bootstrap_for_conflict:
                with use_agency(str(bootstrap_agency.pk), bootstrap_agency.database_name):
                    record_starting_grants(module, str(bootstrap_agency.pk))
        except Exception:
            # The tenant command has already recorded a sanitized failure when it reached its
            # audit boundary. Do not disclose database details to the system-administrator UI.
            raise ModuleChangeRefused(
                "inventory_access_bootstrap_failed"
                if module == INVENTORY
                else "maintenance_access_bootstrap_failed"
            ) from None
    with transaction.atomic(using=ROUTING_ALIAS):
        _check_actor(actor)
        # One change at a time per agency: the "at least one" check reads the current modules.
        agency = (
            Agency.objects.using(ROUTING_ALIAS)
            .select_for_update()
            .filter(pk=agency_id, state=Agency.ACTIVE)
            .first()
        )
        if agency is None:
            raise ModuleChangeRefused("agency_not_active")
        current = subscribed_modules(agency.pk)
        action = AgencyModuleChange.SUBSCRIBE if subscribed else AgencyModuleChange.END
        new = {"module": module, "subscribed": subscribed, "reason": reason}
        prior = {"module": module, "subscribed": module in current}
        try:
            recorded = record_change(
                operation_id=operation_id,
                actor=actor,
                action=action,
                target=("agency", agency.pk),
                prior=prior,
                new=new,
                agency=agency.pk,
                apply=lambda: _refuse_unless_changeable(current, module, subscribed),
            )
        except OperationConflict:
            raise ModuleChangeRefused("operation_id_conflict") from None
        if recorded.replayed:
            # Report the agency's modules now: a later change may have reversed this one.
            return ModuleChange(module, module in current, current, replayed=True)
        AgencyModuleChange(
            agency=agency,
            module=module,
            subscribed=subscribed,
            source=AgencyModuleChange.CONSOLE,
            reason=reason,
            recorded_at=recorded.event.recorded_at,
            audit_event=recorded.event,
        ).save(using=ROUTING_ALIAS)
        changed = current | {module} if subscribed else current - {module}
    return ModuleChange(module, subscribed, frozenset(changed), replayed=False)


def _refuse_unless_changeable(current, module, subscribed):
    """Called only for a new request, after its event is written: a refusal rolls back both."""
    if subscribed and module in current:
        raise ModuleChangeRefused("already_subscribed")
    if not subscribed and module not in current:
        raise ModuleChangeRefused("not_subscribed")
    if not subscribed and current == {module}:
        raise ModuleChangeRefused("last_module")
