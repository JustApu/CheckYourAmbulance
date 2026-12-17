"""Agency condition values for accountable property (SPEC 10.13 PROP-12, 10.5 IAZ-2, OQ-110;
issue #617).

Every agency starts with Good, Fair, Damaged and Unserviceable (``ensure_default_conditions``;
provisioning and ``create_organization`` call it, and migration ``0054_property_conditions_incidents``
seeds the agencies that existed before). A seeded row carries its ``seed_key`` so seeding is
idempotent and never overwrites a rename.

Inventory settings at the agency root adds, renames, reorders, deactivates and reactivates
values. They are never deleted, and an asset, its history and an incident keep the value they
named. A new choice takes an active value only. Every change is an audited command (target
``PROPERTY_CONDITION``) that appends one event with the complete record after the change.
"""

from django.db import transaction

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan
from cya.inventory import stock
from cya.inventory.models import (
    MAX_PROPERTY_CONDITION_NAME,
    MAX_PROPERTY_CONDITION_SORT_ORDER,
    PropertyCondition,
    PropertyConditionEvent,
)
from cya.inventory.receiving import _revision, _run
from cya.inventory.suppliers import CONTROL, name_key

DEFAULT_CONDITIONS = (
    ("GOOD", "Good", 10),
    ("FAIR", "Fair", 20),
    ("DAMAGED", "Damaged", 30),
    ("UNSERVICEABLE", "Unserviceable", 40),
)
FIELDS = frozenset({"name", "sort_order"})
MAX_NAME_KEY = 300
SORT_STEP = 10


def ensure_default_conditions(organization_id):
    """Insert the seeded values the organization lacks; never overwrite or duplicate."""
    with transaction.atomic():
        Organization.objects.select_for_update().filter(pk=organization_id).exists()
        rows = PropertyCondition.objects.filter(organization_id=organization_id)
        keys = set(rows.exclude(seed_key=None).values_list("seed_key", flat=True))
        names = set(rows.values_list("name_key", flat=True))
        missing = [
            PropertyCondition(
                organization_id=organization_id,
                name=name,
                name_key=name_key(name),
                sort_order=sort_order,
                seed_key=seed_key,
            )
            for seed_key, name, sort_order in DEFAULT_CONDITIONS
            if seed_key not in keys and name_key(name) not in names
        ]
        PropertyCondition.objects.bulk_create(missing)
    return len(missing)


def names_at(organization_id, wanted):
    """The name each condition value had at each instant (PROP-12: history keeps each value's
    name at the time). ``wanted`` holds (condition id, instant) pairs; the answer maps each pair,
    with the id as a string, to that name.

    A value's names are its seeded name, if it was seeded (seeding records no event), then the
    name each of its events left, from that event's time. An instant before any of them takes
    the earliest known name."""
    ids = {condition_id for condition_id, _at in wanted}
    if not ids:
        return {}
    seeded = {seed_key: name for seed_key, name, _order in DEFAULT_CONDITIONS}
    current, timelines = {}, {}
    for row in PropertyCondition.objects.filter(organization_id=organization_id, pk__in=ids):
        current[str(row.pk)] = row.name
        timelines[str(row.pk)] = [(None, seeded[row.seed_key])] if row.seed_key in seeded else []
    events = (
        PropertyConditionEvent.objects.filter(organization_id=organization_id, condition_id__in=ids)
        .order_by("condition_id", "sequence")
        .values_list("condition_id", "recorded_at", "snapshot")
    )
    for condition_id, recorded_at, snapshot in events:
        name = snapshot.get("name") if isinstance(snapshot, dict) else None
        if name:
            timelines[str(condition_id)].append((recorded_at, name))
    names = {}
    for condition_id, at in wanted:
        key = str(condition_id)
        timeline = timelines.get(key, [])
        name = timeline[0][1] if timeline else current.get(key)
        for start, value in timeline:
            if start is None or start <= at:
                name = value
        if name is not None:
            names[(key, at)] = name
    return names


def active_conditions(organization_id):
    """The agency's active values in list order: sort order, then name."""
    return list(
        PropertyCondition.objects.filter(organization_id=organization_id, active=True).order_by(
            "sort_order", "name", "id"
        )
    )


def _name(value):
    if not isinstance(value, str) or len(value) > MAX_PROPERTY_CONDITION_NAME:
        raise CommandRefused("INVALID_CONDITION_NAME")
    value = " ".join(value.split())
    if not value or CONTROL.search(value) or len(name_key(value)) > MAX_NAME_KEY:
        raise CommandRefused("INVALID_CONDITION_NAME")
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
        or not 0 <= value <= MAX_PROPERTY_CONDITION_SORT_ORDER
    ):
        raise CommandRefused("INVALID_CONDITION_SORT_ORDER")
    return value


def _values(values, *, sort_required):
    if not isinstance(values, dict) or set(values) - FIELDS or "name" not in values:
        raise CommandRefused("INVALID_CONDITION")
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


def _locked(org_id, condition_id):
    Organization.objects.select_for_update().get(pk=org_id)
    row = (
        PropertyCondition.objects.select_for_update()
        .filter(organization_id=org_id, pk=condition_id)
        .first()
    )
    if row is None:
        raise CommandRefused("CONDITION_NOT_FOUND")
    return row


def _name_taken(org_id, key, exclude=None):
    rows = PropertyCondition.objects.filter(organization_id=org_id, name_key=key)
    if exclude is not None:
        rows = rows.exclude(pk=exclude)
    return rows.exists()


def _write_event(receipt, actor, row, event_type):
    previous = PropertyConditionEvent.objects.filter(condition=row).order_by("-sequence").first()
    PropertyConditionEvent.objects.create(
        organization_id=row.organization_id,
        condition=row,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=snapshot(row),
        recorded_at=receipt.recorded_at,
    )


def _plan(condition_id, apply, audit, prior=None):
    return Plan(
        response_body={"condition_id": condition_id},
        apply=apply,
        target_type="PROPERTY_CONDITION",
        target_id=condition_id,
        prior_snapshot=None if prior is None else {"schema_version": 1, "values": prior},
        new_snapshot={"schema_version": 1, "values": audit},
    )


def create_condition(*, values, **context):
    """Add an active agency-defined value; without a sort order it goes last."""
    org_id = context["organization_id"]
    condition_id = new_id()

    def build(actor):
        _require_settings(actor)
        name, sort_order = _values(values, sort_required=False)
        audit = {}

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            key = name_key(name)
            if _name_taken(org_id, key):
                raise CommandRefused("CONDITION_NAME_EXISTS")
            order = sort_order
            if order is None:
                last = (
                    PropertyCondition.objects.filter(organization_id=org_id)
                    .order_by("-sort_order")
                    .values_list("sort_order", flat=True)
                    .first()
                )
                order = min(MAX_PROPERTY_CONDITION_SORT_ORDER, (last or 0) + SORT_STEP)
            row = PropertyCondition.objects.create(
                id=condition_id,
                organization_id=org_id,
                name=name,
                name_key=key,
                sort_order=order,
            )
            _write_event(receipt, current, row, "CREATED")
            audit.update(snapshot(row))

        return _plan(condition_id, apply, audit)

    return _run(
        context,
        "PROPERTY_CONDITION_CREATE",
        {"values": values},
        build,
    )


def update_condition(*, condition_id, revision, values, **context):
    """Rename a value or move it in the list, at its current revision."""
    canonical_id(condition_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_settings(actor)
        name, sort_order = _values(values, sort_required=True)
        expected = _revision(revision)
        prior, audit = {}, {}

        def apply(receipt, current):
            row = _locked(org_id, condition_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.name == name and row.sort_order == sort_order:
                raise CommandRefused("NO_CHANGE")
            key = name_key(name)
            if _name_taken(org_id, key, exclude=row.pk):
                raise CommandRefused("CONDITION_NAME_EXISTS")
            prior.update(snapshot(row))
            row.name, row.name_key, row.sort_order = name, key, sort_order
            row.revision += 1
            # The event comes first: the database lets the row change only to its latest event.
            _write_event(receipt, current, row, "UPDATED")
            row.save(update_fields=["name", "name_key", "sort_order", "revision"])
            audit.update(snapshot(row))

        return _plan(condition_id, apply, audit, prior)

    return _run(
        context,
        "PROPERTY_CONDITION_UPDATE",
        {"condition_id": condition_id, "revision": revision, "values": values},
        build,
    )


def set_condition_active(*, condition_id, revision, active, **context):
    """Deactivate or reactivate a value; records that name it keep it either way."""
    canonical_id(condition_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_settings(actor)
        expected = _revision(revision)
        if not isinstance(active, bool):
            raise CommandRefused("INVALID_ACTIVE_STATE")
        prior, audit = {}, {}

        def apply(receipt, current):
            row = _locked(org_id, condition_id)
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

        return _plan(condition_id, apply, audit, prior)

    return _run(
        context,
        "PROPERTY_CONDITION_SET_ACTIVE",
        {"condition_id": condition_id, "revision": revision, "active": active},
        build,
    )


def chosen_condition(org_id, condition_id):
    """The active value a command names for a new choice, locked; refused if it is unknown in
    the agency or deactivated (PROP-12). ``None`` stays ``None``: recording condition is
    optional."""
    if condition_id is None:
        return None
    if not isinstance(condition_id, str):
        raise CommandRefused("INVALID_CONDITION")
    try:
        canonical_id(condition_id)
    except (TypeError, ValueError) as error:
        raise CommandRefused("INVALID_CONDITION") from error
    row = (
        PropertyCondition.objects.select_for_update()
        .filter(organization_id=org_id, pk=condition_id, active=True)
        .first()
    )
    if row is None:
        raise CommandRefused("INVALID_CONDITION")
    return row
