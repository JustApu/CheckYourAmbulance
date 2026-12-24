"""Agency disposition reasons (SPEC 10.8 MOV-11, 10.5 IAZ-2; issue #594).

Every agency starts with Expired, Damaged, Discarded and Returned to supplier
(``ensure_default_disposition_reasons``; provisioning and ``create_organization`` call it; agencies
older than these reasons were seeded by a migration that issue #720 folded away). A seeded row carries its
``seed_key`` so seeding is idempotent and never overwrites a rename. The supplier-return seed is
the only reason that names a supplier (MOV-11).

Inventory settings at the agency root adds, renames, reorders, deactivates and reactivates
reasons. They are never deleted, and a disposition keeps the reason it named. A draft may keep a
reason deactivated after it was chosen and may be posted with it; a new choice takes an active
reason only. Every change is an audited command (target ``INVENTORY_DISPOSITION_REASON``) that
appends one event with the complete record after the change.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import stock
from cya.inventory.models import (
    MAX_DISPOSITION_REASON_NAME,
    MAX_DISPOSITION_REASON_SORT_ORDER,
    InventoryDispositionReason,
    InventoryDispositionReasonEvent,
)
from cya.inventory.receiving import _revision, _run
from cya.inventory.suppliers import CONTROL, name_key

DEFAULT_DISPOSITION_REASONS = (
    ("EXPIRED", "Expired", 10),
    ("DAMAGED", "Damaged", 20),
    ("DISCARDED", "Discarded", 30),
    ("RETURNED_TO_SUPPLIER", "Returned to supplier", 40),
)
FIELDS = frozenset({"name", "sort_order"})
MAX_NAME_KEY = 300
SORT_STEP = 10


def ensure_default_disposition_reasons(organization_id):
    """Insert the seeded reasons the organization lacks; never overwrite or duplicate."""
    with transaction.atomic():
        Organization.objects.select_for_update().filter(pk=organization_id).exists()
        rows = InventoryDispositionReason.objects.filter(organization_id=organization_id)
        keys = set(rows.exclude(seed_key=None).values_list("seed_key", flat=True))
        names = set(rows.values_list("name_key", flat=True))
        missing = [
            InventoryDispositionReason(
                organization_id=organization_id,
                name=name,
                name_key=name_key(name),
                sort_order=sort_order,
                seed_key=seed_key,
            )
            for seed_key, name, sort_order in DEFAULT_DISPOSITION_REASONS
            if seed_key not in keys and name_key(name) not in names
        ]
        InventoryDispositionReason.objects.bulk_create(missing)
    return len(missing)


def active_reasons(organization_id):
    """The agency's active reasons in list order: sort order, then name."""
    return list(
        InventoryDispositionReason.objects.filter(
            organization_id=organization_id, active=True
        ).order_by("sort_order", "name", "id")
    )


def _name(value):
    if not isinstance(value, str) or len(value) > MAX_DISPOSITION_REASON_NAME:
        raise CommandRefused("INVALID_DISPOSITION_REASON_NAME")
    value = " ".join(value.split())
    if not value or CONTROL.search(value) or len(name_key(value)) > MAX_NAME_KEY:
        raise CommandRefused("INVALID_DISPOSITION_REASON_NAME")
    return value


def _sort_order(value, *, required):
    if isinstance(value, str):
        value = value.strip()
        if value == "":
            value = None
        elif value.isascii() and value.isdigit() and len(value) <= 7:
            value = int(value)
    if value is None and not required:
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not 0 <= value <= MAX_DISPOSITION_REASON_SORT_ORDER
    ):
        raise CommandRefused("INVALID_DISPOSITION_REASON_SORT_ORDER")
    return value


def _values(values, *, sort_required):
    if not isinstance(values, dict) or set(values) - FIELDS or "name" not in values:
        raise CommandRefused("INVALID_DISPOSITION_REASON")
    return _name(values["name"]), _sort_order(values.get("sort_order"), required=sort_required)


def snapshot(row):
    """The complete record after a change, including the derived name key its history binds."""
    return {
        "name": row.name,
        "name_key": row.name_key,
        "seed_key": row.seed_key,
        "sort_order": row.sort_order,
        "active": row.active,
        "revision": row.revision,
    }


def _require_settings(actor):
    if not stock.allowed_at_root(actor.user, "inventory_settings"):
        raise CommandDenied(actor)


def _locked(org_id, reason_id):
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        InventoryDispositionReason.objects.select_for_update()
        .filter(organization_id=org_id, pk=reason_id)
        .first()
    )
    if row is None:
        raise CommandRefused("DISPOSITION_REASON_NOT_FOUND")
    return row


def _name_taken(org_id, key, exclude=None):
    rows = InventoryDispositionReason.objects.filter(organization_id=org_id, name_key=key)
    if exclude is not None:
        rows = rows.exclude(pk=exclude)
    return rows.exists()


def _write_event(receipt, actor, row, event_type):
    previous = (
        InventoryDispositionReasonEvent.objects.filter(reason=row).order_by("-sequence").first()
    )
    InventoryDispositionReasonEvent.objects.create(
        organization_id=row.organization_id,
        reason=row,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=snapshot(row),
        recorded_at=receipt.recorded_at,
    )


def _plan(reason_id, apply, audit, prior=None):
    return Plan(
        response_body={"reason_id": reason_id},
        apply=apply,
        target_type="INVENTORY_DISPOSITION_REASON",
        target_id=reason_id,
        prior_snapshot=None if prior is None else {"schema_version": 1, "values": prior},
        new_snapshot={"schema_version": 1, "values": audit},
    )


def create_disposition_reason(*, values, **context):
    """Add an active agency-defined reason; without a sort order it goes last."""
    org_id = context["organization_id"]
    reason_id = new_id()

    def build(actor):
        _require_settings(actor)
        name, sort_order = _values(values, sort_required=False)
        audit = {}

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            key = name_key(name)
            if _name_taken(org_id, key):
                raise CommandRefused("DISPOSITION_REASON_NAME_EXISTS")
            order = sort_order
            if order is None:
                last = (
                    InventoryDispositionReason.objects.filter(organization_id=org_id)
                    .order_by("-sort_order")
                    .values_list("sort_order", flat=True)
                    .first()
                )
                order = min(MAX_DISPOSITION_REASON_SORT_ORDER, (last or 0) + SORT_STEP)
            row = InventoryDispositionReason.objects.create(
                id=reason_id,
                organization_id=org_id,
                name=name,
                name_key=key,
                sort_order=order,
            )
            _write_event(receipt, current, row, "CREATED")
            audit.update(snapshot(row))

        return _plan(reason_id, apply, audit)

    return _run(
        context,
        "INVENTORY_DISPOSITION_REASON_CREATE",
        {"values": values},
        build,
    )


def update_disposition_reason(*, reason_id, revision, values, **context):
    """Rename a reason or move it in the list, at its current revision."""
    canonical_id(reason_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_settings(actor)
        name, sort_order = _values(values, sort_required=True)
        expected = _revision(revision)
        prior, audit = {}, {}

        def apply(receipt, current):
            row = _locked(org_id, reason_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.name == name and row.sort_order == sort_order:
                raise CommandRefused("NO_CHANGE")
            key = name_key(name)
            if _name_taken(org_id, key, exclude=row.pk):
                raise CommandRefused("DISPOSITION_REASON_NAME_EXISTS")
            prior.update(snapshot(row))
            row.name, row.name_key, row.sort_order = name, key, sort_order
            row.revision += 1
            # The event comes first: the database lets the row change only to its latest event.
            _write_event(receipt, current, row, "UPDATED")
            row.save(update_fields=["name", "name_key", "sort_order", "revision"])
            audit.update(snapshot(row))

        return _plan(reason_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_DISPOSITION_REASON_UPDATE",
        {"reason_id": reason_id, "revision": revision, "values": values},
        build,
    )


def set_disposition_reason_active(*, reason_id, revision, active, **context):
    """Deactivate or reactivate a reason; dispositions that name it keep it either way."""
    canonical_id(reason_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_settings(actor)
        expected = _revision(revision)
        if not isinstance(active, bool):
            raise CommandRefused("INVALID_ACTIVE_STATE")
        prior, audit = {}, {}

        def apply(receipt, current):
            row = _locked(org_id, reason_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.active == active:
                raise CommandRefused("NO_CHANGE")
            prior.update(snapshot(row))
            row.active = active
            row.revision += 1
            _write_event(receipt, current, row, "REACTIVATED" if active else "DEACTIVATED")
            row.save(update_fields=["active", "revision"])
            audit.update(snapshot(row))

        return _plan(reason_id, apply, audit, prior)

    return _run(
        context,
        "INVENTORY_DISPOSITION_REASON_SET_ACTIVE",
        {"reason_id": reason_id, "revision": revision, "active": active},
        build,
    )
