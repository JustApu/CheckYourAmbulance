"""Expiration warning intervals (SPEC 18.0.0 EXW-1, EXW-2, EXW-4; issue #609).

The agency's default intervals are a core setting; a module may override them for itself, and an
override replaces the default set for that module (EXW-4). Ambulance checks' override is the
VEHICLE_CHECKS scope and Inventory's the INVENTORY scope (issue #601); in Inventory an item may
also override them (catalog_item.expiry_warning_days, cya.inventory.stock). Each maintenance
module's own scope is for its contracts (SPEC 19.0.0 MAL-1, issue #813). Each revision is an append-only
`expiry_warning_setting` row and the latest per (organization, scope) applies. An agency that
never set a default has no intervals, so nothing is classified until an Administrator sets them.

Only an Administrator changes them (§3.3): the default under the core notifications action, the
Ambulance checks override under that module's thresholds action, and the Inventory override
under configure_inventory_expiry_warnings, the same row's Inventory part (§3.3a); the maintenance
modules have such a part each. The module gate
refuses a module's override while the agency does not have that module. The organization row lock serializes revision numbers.
The authorizer comes from cya.core.authorizers (a lazy import), as other core Administration
commands' do (cya.accounts.administration).
"""

from cya.accounts.fields import new_id
from cya.authorization.persistence import digest
from cya.core.audit_commands import Plan, run_command
from cya.core.models import (
    EXPIRY_SCOPES,
    MAX_EXPIRY_DAYS,
    MAX_EXPIRY_INTERVALS,
    ExpiryWarningSetting,
)

COMMAND = "EXPIRY_WARNING_SET"
DEFAULT = "DEFAULT"
VEHICLE_CHECKS = "VEHICLE_CHECKS"
INVENTORY = "INVENTORY"
VEHICLE_MAINTENANCE = "VEHICLE_MAINTENANCE"
EQUIPMENT_MAINTENANCE = "EQUIPMENT_MAINTENANCE"
ACTIONS = {
    DEFAULT: "configure_notifications",
    VEHICLE_CHECKS: "configure_schedules_thresholds_notifications",
    INVENTORY: "configure_inventory_expiry_warnings",
    VEHICLE_MAINTENANCE: "configure_vehicle_maintenance_expiry_warnings",
    EQUIPMENT_MAINTENANCE: "configure_equipment_maintenance_expiry_warnings",
}


class ExpiryWarningError(ValueError):
    def __init__(self, message, *, code, status, path=None):
        super().__init__(message)
        self.code = code
        self.status = status
        self.path = path


def _latest(organization_id, scope):
    return (
        ExpiryWarningSetting.objects.filter(organization_id=organization_id, scope=scope)
        .order_by("-revision")
        .first()
    )


def default_days(organization_id):
    """The agency's default intervals, largest first; [] when never set."""
    row = _latest(organization_id, DEFAULT)
    return list(row.days) if row else []


def override(organization_id, scope):
    """A module's own intervals, or None when it uses the agency default."""
    row = _latest(organization_id, scope)
    return None if row is None or row.use_default else list(row.days)


def effective_days(organization_id, scope):
    """The intervals a module classifies with: its override, else the agency default (EXW-4)."""
    own = override(organization_id, scope)
    return default_days(organization_id) if own is None else own


def classify(days_left, intervals):
    """The smallest interval N with 0 <= days_left <= N, or None (EXW-2).

    A date already past (days_left < 0) is expired, which SEAL-8 and LOT-3 handle; an unknown
    expiry is never passed here.
    """
    if days_left < 0:
        return None
    fitting = [n for n in intervals if days_left <= n]
    return min(fitting) if fitting else None


def normalize(days):
    """Validate a list of whole days and return it distinct and largest first."""
    if not isinstance(days, list) or len(days) > MAX_EXPIRY_INTERVALS:
        raise ExpiryWarningError(
            f"give at most {MAX_EXPIRY_INTERVALS} intervals", code="MALFORMED_REQUEST", status=400
        )
    if any(type(n) is not int or not 1 <= n <= MAX_EXPIRY_DAYS for n in days):
        raise ExpiryWarningError(
            f"each interval is a whole number of days from 1 to {MAX_EXPIRY_DAYS}",
            code="MALFORMED_REQUEST",
            status=400,
        )
    if len(set(days)) != len(days):
        raise ExpiryWarningError(
            "each interval may appear once", code="MALFORMED_REQUEST", status=400
        )
    return sorted(days, reverse=True)


def set_expiry_warnings(
    *,
    scope,
    days=None,
    use_default=False,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    """An Administrator sets a scope's intervals, or (for a module) returns it to the default."""
    from cya.authorization.backend import canonical_id
    from cya.core.authorizers import authorizer

    canonical_id(organization_id)
    canonical_id(actor_id)
    if scope not in EXPIRY_SCOPES:
        raise ExpiryWarningError("unknown scope", code="MALFORMED_REQUEST", status=400)
    if type(use_default) is not bool or (use_default and scope == DEFAULT):
        raise ExpiryWarningError(
            "only a module override can use the agency default",
            code="MALFORMED_REQUEST",
            status=400,
        )
    if use_default and days:
        raise ExpiryWarningError(
            "use the agency default or give intervals, not both",
            code="MALFORMED_REQUEST",
            status=400,
        )
    days = [] if use_default else normalize(days if days is not None else [])
    org = organization_id

    def build(actor):
        previous = _latest(org, scope)
        before = (
            None
            if previous is None
            else {"days": list(previous.days), "use_default": previous.use_default}
        )
        after = {"days": days, "use_default": use_default}
        unchanged = before == after or (before is None and scope != DEFAULT and use_default)
        if unchanged:
            raise ExpiryWarningError("nothing to change", code="NO_CHANGE", status=409)
        revision = ExpiryWarningSetting.objects.filter(organization_id=org, scope=scope).count() + 1
        setting_id = new_id()

        def apply(receipt, current):
            ExpiryWarningSetting.objects.create(
                id=setting_id,
                organization_id=org,
                scope=scope,
                revision=revision,
                days=days,
                use_default=use_default,
                command=receipt,
                recorded_at=receipt.recorded_at,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
            )

        body = {"code": COMMAND, "scope": scope, "revision": revision, **after}
        return Plan(
            response_body=body,
            apply=apply,
            target_type="ORGANIZATION",
            target_id=org,
            prior_snapshot={"schema_version": 1, "values": {"scope": scope, **(before or {})}},
            new_snapshot={"schema_version": 1, "values": body},
        )

    return run_command(
        organization_id=org,
        operation_id=operation_id,
        command_type=COMMAND,
        request_digest=digest({"scope": scope, "days": days, "use_default": use_default}),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=authorizer(org, actor_id, ACTIONS[scope], lock_organization=True),
        prepare=build,
    )
