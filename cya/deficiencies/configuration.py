"""Audited, append-only category and severity configuration (issue #526)."""

import re
from datetime import datetime
from uuid import UUID

from django.db.models import OuterRef, Subquery

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.persistence import digest
from cya.core.audit_commands import Plan, run_command
from cya.core.models import AuditEvent, CommandReceipt
from cya.deficiencies.commands import _authorizer, _operation_id
from cya.deficiencies.models import MAX_DESCRIPTION, DeficiencyCategory, DeficiencySeverity
from cya.deficiencies.service import DeficiencyError
from cya.routing.modules import CHECK_SETTINGS

ACTION = "configure_deficiency_categories_severities"
CATEGORY_COMMAND = "DEFICIENCY_CATEGORY_CONFIGURED"
SEVERITY_COMMAND = "DEFICIENCY_SEVERITY_CONFIGURED"
SEVERITY_REORDER_COMMAND = "DEFICIENCY_SEVERITIES_REORDERED"
CODE_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")


def _text(value, path, maximum):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise DeficiencyError("INVALID_CONFIGURATION", f"{path} is invalid", path=path)
    return value.strip()


def _bool(value, path):
    if type(value) is not bool:
        raise DeficiencyError("INVALID_CONFIGURATION", f"{path} must be true or false", path=path)
    return value


def _rank(value, path="rank"):
    if type(value) is not int or value < 1 or value > 65535:
        raise DeficiencyError("INVALID_CONFIGURATION", f"{path} must be a positive rank", path=path)
    return value


def _validate_identity(organization_id, actor_id, operation_id):
    for value, path in ((organization_id, "organization_id"), (actor_id, "actor_id")):
        try:
            if str(UUID(value)) != value:
                raise ValueError
        except (TypeError, ValueError):
            raise DeficiencyError(
                "INVALID_CONFIGURATION", f"{path} is invalid", path=path
            ) from None
    _operation_id(operation_id)


def _refused(code, message, path=None):
    raise DeficiencyError(code, message, path=path)


def _current_categories(organization_id):
    current = {}
    for row in DeficiencyCategory.objects.filter(organization_id=organization_id).order_by(
        "stable_category_id", "revision"
    ):
        current[row.stable_category_id] = row
    return current


def _current_severities(organization_id):
    current = {}
    for row in DeficiencySeverity.objects.filter(organization_id=organization_id).order_by(
        "code", "revision"
    ):
        current[row.code] = row
    return current


def _snapshot(row, fields):
    if row is None:
        return None
    result = {}
    for name in fields:
        value = getattr(row, name)
        if isinstance(value, datetime):
            value = value.isoformat()
        result[name] = value
    return result


def configure_category(
    *,
    category_id,
    label,
    supply_related,
    vehicle_related,
    active,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    """Add or revise a category. `category_id=None` creates a new stable identity."""
    _validate_identity(organization_id, actor_id, operation_id)
    label = _text(label, "label", 200)
    supply_related = _bool(supply_related, "supply_related")
    vehicle_related = _bool(vehicle_related, "vehicle_related")
    active = _bool(active, "active")
    if category_id is not None:
        try:
            if str(UUID(category_id)) != category_id:
                raise ValueError
        except (TypeError, ValueError):
            raise DeficiencyError(
                "INVALID_CONFIGURATION", "category_id is invalid", path="category_id"
            ) from None

    def build(actor):
        organization = Organization.objects.select_for_update().get(pk=organization_id)
        current = _current_categories(organization_id)
        prior = current.get(category_id) if category_id else None
        if category_id and prior is None:
            _refused("CATEGORY_NOT_FOUND", "the category was not found", "category_id")
        if prior and (prior.label, prior.supply_related, prior.vehicle_related, prior.active) == (
            label,
            supply_related,
            vehicle_related,
            active,
        ):
            _refused("CONFIGURATION_UNCHANGED", "the category already has these values", "label")
        next_active = (
            sum(row.active for row in current.values())
            - int(bool(prior and prior.active))
            + int(active)
        )
        if next_active < 1:
            _refused("LAST_ACTIVE_CATEGORY", "at least one category must remain active", "active")
        stable_id = category_id or new_id()
        revision = prior.revision + 1 if prior else 1
        row_id = new_id()
        values = {
            "stable_category_id": stable_id,
            "revision": revision,
            "label": label,
            "supply_related": supply_related,
            "vehicle_related": vehicle_related,
            "active": active,
        }
        audit_values = {"revision_id": row_id, **values}
        prior_values = _snapshot(prior, tuple(values))

        def apply(receipt, _current_actor):
            DeficiencyCategory.objects.create(
                id=row_id,
                organization=organization,
                **values,
                effective_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"stable_category_id": stable_id, "revision": revision, "active": active},
            apply=apply,
            response_status=201 if prior is None else 200,
            target_type="ORGANIZATION",
            target_id=organization_id,
            prior_snapshot={"schema_version": 1, "values": prior_values} if prior_values else None,
            new_snapshot={"schema_version": 1, "values": audit_values},
        )

    build.cya_module = CHECK_SETTINGS
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=CATEGORY_COMMAND,
        request_digest=digest(
            {
                "category_id": category_id,
                "label": label,
                "supply_related": supply_related,
                "vehicle_related": vehicle_related,
                "active": active,
            }
        ),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(organization_id, actor_id, ACTION, lock_organization=True),
        prepare=build,
    )


def configure_severity(
    *,
    code,
    label,
    description,
    rank,
    active,
    organization_id,
    actor_id,
    operation_id,
    correlation_id,
    request_attempt_id,
):
    """Add or revise one severity code; ranks among active levels are unique."""
    _validate_identity(organization_id, actor_id, operation_id)
    if not isinstance(code, str) or not CODE_PATTERN.fullmatch(code) or len(code) > 30:
        raise DeficiencyError("INVALID_CONFIGURATION", "code is invalid", path="code")
    label = _text(label, "label", 40)
    description = _text(description, "description", MAX_DESCRIPTION)
    rank = _rank(rank)
    active = _bool(active, "active")

    def build(actor):
        organization = Organization.objects.select_for_update().get(pk=organization_id)
        current = _current_severities(organization_id)
        prior = current.get(code)
        if prior and (prior.label, prior.description, prior.rank, prior.active) == (
            label,
            description,
            rank,
            active,
        ):
            _refused("CONFIGURATION_UNCHANGED", "the severity already has these values", "label")
        next_levels = {key: (row.rank, row.active) for key, row in current.items()}
        next_levels[code] = (rank, active)
        active_levels = [state for state in next_levels.values() if state[1]]
        if not active_levels:
            _refused("LAST_ACTIVE_SEVERITY", "at least one severity must remain active", "active")
        ranks = [level_rank for level_rank, _is_active in active_levels]
        if len(ranks) != len(set(ranks)):
            _refused("DUPLICATE_ACTIVE_RANK", "active severity ranks must be unique", "rank")
        revision = prior.revision + 1 if prior else 1
        row_id = new_id()
        values = {
            "code": code,
            "revision": revision,
            "label": label,
            "description": description,
            "rank": rank,
            "active": active,
        }
        audit_values = {"revision_id": row_id, **values}
        prior_values = _snapshot(prior, tuple(values))

        def apply(receipt, _current_actor):
            DeficiencySeverity.objects.create(
                id=row_id, organization=organization, **values, effective_at=receipt.recorded_at
            )

        return Plan(
            response_body={"code": code, "revision": revision, "active": active},
            apply=apply,
            response_status=201 if prior is None else 200,
            target_type="ORGANIZATION",
            target_id=organization_id,
            prior_snapshot={"schema_version": 1, "values": prior_values} if prior_values else None,
            new_snapshot={"schema_version": 1, "values": audit_values},
        )

    build.cya_module = CHECK_SETTINGS
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=SEVERITY_COMMAND,
        request_digest=digest(
            {
                "code": code,
                "label": label,
                "description": description,
                "rank": rank,
                "active": active,
            }
        ),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(organization_id, actor_id, ACTION, lock_organization=True),
        prepare=build,
    )


def reorder_severities(
    *, ranks, organization_id, actor_id, operation_id, correlation_id, request_attempt_id
):
    """Re-rank every currently active level in one receipt and one transaction."""
    _validate_identity(organization_id, actor_id, operation_id)
    if not isinstance(ranks, dict) or not ranks:
        raise DeficiencyError(
            "INVALID_CONFIGURATION", "ranks must be a nonempty object", path="ranks"
        )
    normalized = {}
    for code, value in ranks.items():
        if not isinstance(code, str) or not CODE_PATTERN.fullmatch(code):
            raise DeficiencyError("INVALID_CONFIGURATION", "severity code is invalid", path="ranks")
        normalized[code] = _rank(value, "ranks")
    if len(set(normalized.values())) != len(normalized):
        _refused("DUPLICATE_ACTIVE_RANK", "active severity ranks must be unique", "ranks")

    def build(actor):
        organization = Organization.objects.select_for_update().get(pk=organization_id)
        current = _current_severities(organization_id)
        active = {code: row for code, row in current.items() if row.active}
        if set(normalized) != set(active):
            _refused(
                "STALE_SEVERITY_SET",
                "ranks must name every active severity exactly once",
                "ranks",
            )
        changed = [
            (code, row, normalized[code])
            for code, row in active.items()
            if row.rank != normalized[code]
        ]
        if not changed:
            _refused("CONFIGURATION_UNCHANGED", "severity ranks already match", "ranks")
        plans = [(code, prior, rank, new_id(), prior.revision + 1) for code, prior, rank in changed]

        def apply(receipt, _current_actor):
            for code, prior, rank, row_id, revision in plans:
                values = {
                    "code": code,
                    "revision": revision,
                    "label": prior.label,
                    "description": prior.description,
                    "rank": rank,
                    "active": True,
                }
                DeficiencySeverity.objects.create(
                    id=row_id,
                    organization=organization,
                    **values,
                    effective_at=receipt.recorded_at,
                )

        result = [
            {"code": code, "revision": revision, "rank": rank, "revision_id": row_id}
            for code, _prior, rank, row_id, revision in plans
        ]
        prior_values = {
            "severities": [
                {
                    "code": code,
                    "revision": prior.revision,
                    "revision_id": str(prior.pk),
                    "label": prior.label,
                    "description": prior.description,
                    "rank": prior.rank,
                    "active": prior.active,
                }
                for code, prior, _rank_value, _row_id, _revision in plans
            ]
        }
        return Plan(
            response_body={"severities": result},
            apply=apply,
            response_status=200,
            target_type="ORGANIZATION",
            target_id=organization_id,
            prior_snapshot={"schema_version": 1, "values": prior_values},
            new_snapshot={"schema_version": 1, "values": {"severities": result}},
        )

    build.cya_module = CHECK_SETTINGS
    return run_command(
        organization_id=organization_id,
        operation_id=operation_id,
        command_type=SEVERITY_REORDER_COMMAND,
        request_digest=digest(normalized),
        correlation_id=correlation_id,
        request_attempt_id=request_attempt_id,
        authorize=_authorizer(organization_id, actor_id, ACTION, lock_organization=True),
        prepare=build,
    )


MAX_CONFIGURATION_HISTORY = 500


def configuration_history(organization_id, as_of=None):
    """Return a bounded set of the newest category/severity revisions and their actors."""
    from django.utils import timezone

    from cya.shell.templatetags.station_time import station_strftime

    cutoff = as_of or timezone.now()
    category_rows = list(
        DeficiencyCategory.objects.filter(
            organization_id=organization_id, effective_at__lte=cutoff
        ).order_by("-effective_at", "-id")[: MAX_CONFIGURATION_HISTORY + 1]
    )
    severity_rows = list(
        DeficiencySeverity.objects.filter(
            organization_id=organization_id, effective_at__lte=cutoff
        ).order_by("-effective_at", "-id")[: MAX_CONFIGURATION_HISTORY + 1]
    )
    history_truncated = (
        len(category_rows) > MAX_CONFIGURATION_HISTORY
        or len(severity_rows) > MAX_CONFIGURATION_HISTORY
    )
    categories = category_rows[:MAX_CONFIGURATION_HISTORY]
    severities = severity_rows[:MAX_CONFIGURATION_HISTORY]
    categories.sort(key=lambda row: (row.stable_category_id, row.revision))
    severities.sort(key=lambda row: (row.code, row.revision))
    current_categories = list(
        DeficiencyCategory.objects.filter(organization_id=organization_id, effective_at__lte=cutoff)
        .filter(
            pk=Subquery(
                DeficiencyCategory.objects.filter(
                    organization_id=organization_id,
                    effective_at__lte=cutoff,
                    stable_category_id=OuterRef("stable_category_id"),
                )
                .order_by("-revision")
                .values("pk")[:1]
            )
        )
        .order_by("label", "stable_category_id")[: MAX_CONFIGURATION_HISTORY + 1]
    )
    current_severities = list(
        DeficiencySeverity.objects.filter(organization_id=organization_id, effective_at__lte=cutoff)
        .filter(
            pk=Subquery(
                DeficiencySeverity.objects.filter(
                    organization_id=organization_id,
                    effective_at__lte=cutoff,
                    code=OuterRef("code"),
                )
                .order_by("-revision")
                .values("pk")[:1]
            )
        )
        .order_by("rank", "code")[: MAX_CONFIGURATION_HISTORY + 1]
    )
    history_truncated = history_truncated or (
        len(current_categories) > MAX_CONFIGURATION_HISTORY
        or len(current_severities) > MAX_CONFIGURATION_HISTORY
    )
    current_categories = current_categories[:MAX_CONFIGURATION_HISTORY]
    current_severities = current_severities[:MAX_CONFIGURATION_HISTORY]
    rows = categories + severities + current_categories + current_severities
    events = {}
    revision_ids = {str(row.pk) for row in rows}
    audit_rows = list(
        AuditEvent.objects.filter(
            organization_id=organization_id,
            target_type="ORGANIZATION",
            target_id=organization_id,
            action__in=(CATEGORY_COMMAND, SEVERITY_COMMAND, SEVERITY_REORDER_COMMAND),
            recorded_at__lte=cutoff,
        )
        .select_related("actor_user")
        .order_by("-recorded_at", "-id")[: 10 * MAX_CONFIGURATION_HISTORY + 1]
    )
    history_truncated = history_truncated or len(audit_rows) > 10 * MAX_CONFIGURATION_HISTORY
    for event in audit_rows[: 10 * MAX_CONFIGURATION_HISTORY]:
        snapshot = event.new_snapshot or {}
        values = snapshot.get("values", {})
        revision_id = values.get("revision_id")
        if revision_id in revision_ids:
            events[revision_id] = event
        for severity in values.get("severities", []):
            revision_id = severity.get("revision_id")
            if revision_id in revision_ids:
                events[revision_id] = event
    receipts = {
        receipt.pk: receipt
        for receipt in CommandReceipt.objects.filter(
            organization_id=organization_id,
            pk__in=[event.command_id for event in events.values() if event.command_id],
        )
    }

    def present(row):
        event = events.get(str(row.pk))
        receipt = receipts.get(event.command_id) if event and event.command_id else None
        values = {
            field: getattr(row, field) for field in ("label", "active", "revision", "effective_at")
        }
        if isinstance(row, DeficiencyCategory):
            values.update(
                {
                    "category_id": row.stable_category_id,
                    "supply_related": row.supply_related,
                    "vehicle_related": row.vehicle_related,
                }
            )
        else:
            values.update({"code": row.code, "description": row.description, "rank": row.rank})
        values.update(
            {
                "id": row.pk,
                "actor_user_id": event.actor_user_id if event else None,
                "actor_display_name": (
                    event.actor_user.display_name if event and event.actor_user_id else None
                ),
                "actor_roles_at_time": event.roles_at_time if event else [],
                "operation_id": receipt.operation_id if receipt else None,
                "effective_at_display": station_strftime(row.effective_at, "seconds"),
            }
        )
        return values

    category_history = [present(row) for row in categories]
    severity_history = [present(row) for row in severities]
    return {
        "categories": [present(row) for row in current_categories],
        "category_history": category_history,
        "severities": [present(row) for row in current_severities],
        "severity_history": severity_history,
        "history_truncated": history_truncated,
    }
