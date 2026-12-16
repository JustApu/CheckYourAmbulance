"""Agency receipt types (SPEC 10.8 MOV-1, 10.5 IAZ-2, AC-50 item 8; issue #668).

Each agency keeps its own list of receipt types: a name, a sort order and an active flag. Every
agency starts with Purchase, Donation and Other (``ensure_default_receipt_types``; provisioning
and ``create_organization`` call it, and migration ``0024_receipt_types`` seeded the agencies that
existed before). A seeded row carries its ``seed_key``, so seeding again matches by key, never by
name: it neither duplicates a type nor overwrites one an agency renamed.

Catalog management at the agency root (the ``catalog`` grant at the agency root, as for
suppliers) adds, renames, reorders, deactivates and reactivates types. Types are never deleted,
and a posted receipt keeps its type. A draft keeps a type deactivated after it was chosen and may
be posted with it; a new receipt, or a draft whose type changes, takes an active type only
(cya.inventory.receiving). Every change is an audited command (target ``RECEIPT_TYPE``) that
appends one ReceiptTypeEvent with the complete record after the change. Creating inserts the row
and then its CREATED event; every other change writes its event first and then updates the row,
because migration ``0025_receipt_type_rules`` lets a row change only to the snapshot of its
type's latest event, at the next revision.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandRefused, Plan
from cya.inventory.models import (
    MAX_RECEIPT_TYPE_NAME,
    MAX_RECEIPT_TYPE_SORT_ORDER,
    ReceiptType,
    ReceiptTypeEvent,
)
from cya.inventory.suppliers import CONTROL, _require_catalog, _revision, _run, name_key

# (seed_key, name, sort_order): the types every agency starts with (owner, 2026-12-16).
DEFAULT_RECEIPT_TYPES = (
    ("PURCHASE", "Purchase", 10),
    ("DONATION", "Donation", 20),
    ("OTHER", "Other", 30),
)
FIELDS = frozenset({"name", "sort_order"})
# Case folding can lengthen a name (ß folds to ss), so the key holds three characters per name
# character; a key that would still not fit is refused rather than failing in the database.
MAX_NAME_KEY = 300
SORT_STEP = 10


def ensure_default_receipt_types(organization_id):
    """Insert the seeded types the organization lacks; returns how many were inserted.

    Idempotent and never overwrites: a seeded row is found by its ``seed_key`` whatever it is
    now called, and is left as it is. A seed whose name another type of the agency already uses
    is skipped rather than renamed. The organization row is locked first, so two callers cannot
    both seed. Seeding is part of creating the agency and writes no command or event.
    """
    with transaction.atomic():
        Organization.objects.select_for_update().filter(pk=organization_id).exists()
        rows = ReceiptType.objects.filter(organization_id=organization_id)
        keys = set(rows.exclude(seed_key=None).values_list("seed_key", flat=True))
        names = set(rows.values_list("name_key", flat=True))
        missing = [
            ReceiptType(
                organization_id=organization_id,
                name=name,
                name_key=name_key(name),
                sort_order=sort_order,
                seed_key=seed_key,
            )
            for seed_key, name, sort_order in DEFAULT_RECEIPT_TYPES
            if seed_key not in keys and name_key(name) not in names
        ]
        ReceiptType.objects.bulk_create(missing)
    return len(missing)


def active_types(organization_id):
    """The agency's active types in list order: sort order, then name."""
    return list(
        ReceiptType.objects.filter(organization_id=organization_id, active=True).order_by(
            "sort_order", "name", "id"
        )
    )


def _name(value):
    if not isinstance(value, str) or len(value) > MAX_RECEIPT_TYPE_NAME:
        raise CommandRefused("INVALID_RECEIPT_TYPE_NAME")
    value = " ".join(value.split())
    if not value or CONTROL.search(value) or len(name_key(value)) > MAX_NAME_KEY:
        raise CommandRefused("INVALID_RECEIPT_TYPE_NAME")
    return value


def _sort_order(value, *, required):
    """A whole number from 0 to MAX_RECEIPT_TYPE_SORT_ORDER; None (or blank) when not required."""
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
        or not 0 <= value <= MAX_RECEIPT_TYPE_SORT_ORDER
    ):
        raise CommandRefused("INVALID_RECEIPT_TYPE_SORT_ORDER")
    return value


def _values(values, *, sort_required):
    if not isinstance(values, dict) or set(values) - FIELDS or "name" not in values:
        raise CommandRefused("INVALID_RECEIPT_TYPE")
    return _name(values["name"]), _sort_order(values.get("sort_order"), required=sort_required)


def snapshot(row):
    return {
        "name": row.name,
        "sort_order": row.sort_order,
        "active": row.active,
        "revision": row.revision,
    }


def _write_event(receipt, actor, row, event_type):
    previous = ReceiptTypeEvent.objects.filter(receipt_type=row).order_by("-sequence").first()
    ReceiptTypeEvent.objects.create(
        organization_id=row.organization_id,
        receipt_type=row,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=snapshot(row),
        recorded_at=receipt.recorded_at,
    )


def _locked(org_id, receipt_type_id):
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        ReceiptType.objects.select_for_update()
        .filter(organization_id=org_id, pk=receipt_type_id)
        .first()
    )
    if row is None:
        raise CommandRefused("RECEIPT_TYPE_NOT_FOUND")
    return row


def _name_taken(org_id, key, exclude=None):
    rows = ReceiptType.objects.filter(organization_id=org_id, name_key=key)
    if exclude is not None:
        rows = rows.exclude(pk=exclude)
    return rows.exists()


def _plan(receipt_type_id, apply, audit, prior=None):
    """The command's plan; ``audit`` (and ``prior``) are filled by ``apply``, which runs first."""
    return Plan(
        response_body={"receipt_type_id": receipt_type_id},
        apply=apply,
        target_type="RECEIPT_TYPE",
        target_id=receipt_type_id,
        prior_snapshot=None if prior is None else {"schema_version": 1, "values": prior},
        new_snapshot={"schema_version": 1, "values": audit},
    )


def create_receipt_type(*, values, **context):
    """Add an active type; without a sort order it goes after the last type of the list."""
    org_id = context["organization_id"]
    receipt_type_id = new_id()

    def build(actor):
        _require_catalog(actor, context)
        name, sort_order = _values(values, sort_required=False)
        audit = {}

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            key = name_key(name)
            if _name_taken(org_id, key):
                raise CommandRefused("RECEIPT_TYPE_NAME_EXISTS")
            order = sort_order
            if order is None:
                last = (
                    ReceiptType.objects.filter(organization_id=org_id)
                    .order_by("-sort_order")
                    .values_list("sort_order", flat=True)
                    .first()
                )
                order = min(MAX_RECEIPT_TYPE_SORT_ORDER, (last or 0) + SORT_STEP)
            row = ReceiptType.objects.create(
                id=receipt_type_id,
                organization_id=org_id,
                name=name,
                name_key=key,
                sort_order=order,
            )
            _write_event(receipt, current, row, "CREATED")
            audit.update(snapshot(row))

        return _plan(receipt_type_id, apply, audit)

    return _run(context, "RECEIPT_TYPE_CREATE", {"values": values}, build)


def update_receipt_type(*, receipt_type_id, revision, values, **context):
    """Rename a type or move it in the list (its sort order), at its current revision."""
    canonical_id(receipt_type_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        name, sort_order = _values(values, sort_required=True)
        expected = _revision(revision)
        prior, audit = {}, {}

        def apply(receipt, current):
            row = _locked(org_id, receipt_type_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.name == name and row.sort_order == sort_order:
                raise CommandRefused("NO_CHANGE")
            key = name_key(name)
            if _name_taken(org_id, key, exclude=row.pk):
                raise CommandRefused("RECEIPT_TYPE_NAME_EXISTS")
            prior.update(snapshot(row))
            row.name, row.name_key, row.sort_order = name, key, sort_order
            row.revision += 1
            # The event comes first: the database lets the row change only to its latest event.
            _write_event(receipt, current, row, "UPDATED")
            row.save(update_fields=["name", "name_key", "sort_order", "revision"])
            audit.update(snapshot(row))

        return _plan(receipt_type_id, apply, audit, prior)

    return _run(
        context,
        "RECEIPT_TYPE_UPDATE",
        {"receipt_type_id": receipt_type_id, "revision": revision, "values": values},
        build,
    )


def set_receipt_type_active(*, receipt_type_id, revision, active, **context):
    """Deactivate or reactivate a type; receipts that name it keep it either way (MOV-1)."""
    canonical_id(receipt_type_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        expected = _revision(revision)
        if not isinstance(active, bool):
            raise CommandRefused("INVALID_ACTIVE_STATE")
        prior, audit = {}, {}

        def apply(receipt, current):
            row = _locked(org_id, receipt_type_id)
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

        return _plan(receipt_type_id, apply, audit, prior)

    return _run(
        context,
        "RECEIPT_TYPE_SET_ACTIVE",
        {"receipt_type_id": receipt_type_id, "revision": revision, "active": active},
        build,
    )
