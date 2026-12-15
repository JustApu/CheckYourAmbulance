"""Audited supplier-directory commands (SPEC 10.6 CAT-8, issue #582).

Suppliers are shared records (INVM-2): managing them needs the agency-wide ``catalog`` grant at
the agency root (IAZ-2). While receiving (MOV-1), a user with ``manage_stock`` at the receiving
location may also add one when the agency allows it (CAT-8 [P]); see
``receiving_may_add_suppliers``. Suppliers are never deleted: an inactive supplier stays
readable and every reference to it is kept. Each change appends a SupplierEvent with the
complete post-change record.
"""

import re

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory.access import current_entries, current_role_ids, location_path, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.models import StorageLocation, Supplier, SupplierEvent

FIELDS = {
    # field: (limit, multi-line)
    "name": (200, False),
    "supplier_type": (100, False),
    "contact_person": (200, False),
    "email": (254, False),
    "phone": (40, False),
    "address": (1000, True),
    "website": (300, False),
    "account_number": (100, False),
    "notes": (2000, True),
}
CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
WEBSITE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)


def receiving_may_add_suppliers(organization_id):
    """Whether this agency lets users who receive stock add a supplier (CAT-8 [P]).

    The agency's Inventory settings (IAZ-2 inventory settings) do not exist yet; until the issue
    that adds them stores this choice, the answer is no, so only catalog managers add suppliers.
    """
    del organization_id
    return False


def name_key(name):
    """The agency-unique matching key for a supplier name (IRP-4 matches suppliers by name)."""
    return " ".join(name.split()).casefold()


def _values(values):
    if not isinstance(values, dict) or set(values) - set(FIELDS):
        raise CommandRefused("INVALID_SUPPLIER")
    cleaned = {}
    for field, (limit, multiline) in FIELDS.items():
        value = values.get(field)
        if value is None:
            value = ""
        if not isinstance(value, str) or len(value) > limit:
            raise CommandRefused(f"INVALID_SUPPLIER_{field.upper()}")
        value = value.replace("\r\n", "\n").strip()
        if CONTROL.search(value) or (not multiline and "\n" in value):
            raise CommandRefused(f"INVALID_SUPPLIER_{field.upper()}")
        cleaned[field] = value
    if not cleaned["name"]:
        raise CommandRefused("INVALID_SUPPLIER_NAME")
    cleaned["name"] = " ".join(cleaned["name"].split())
    if cleaned["email"] and not EMAIL.match(cleaned["email"]):
        raise CommandRefused("INVALID_SUPPLIER_EMAIL")
    if cleaned["website"] and not WEBSITE.match(cleaned["website"]):
        raise CommandRefused("INVALID_SUPPLIER_WEBSITE")
    return cleaned


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CommandRefused("INVALID_REVISION")
    return value


def _decide(actor, organization_id, permission, path):
    roles = current_role_ids(actor.user)
    entries = current_entries(organization_id=organization_id, role_ids=roles)
    return resolve_access(
        role_ids=roles, permission=permission, location_path=path, entries=entries
    ).allowed


def _require_catalog(actor, context):
    if not _decide(actor, context["organization_id"], "catalog", (None,)):
        raise CommandDenied(actor)


def _require_create(actor, context, receiving_location_id):
    """Catalog managers may add a supplier; so may a receiver, where the agency allows it."""
    org_id = context["organization_id"]
    if _decide(actor, org_id, "catalog", (None,)):
        return
    if receiving_location_id is None or not receiving_may_add_suppliers(org_id):
        raise CommandDenied(actor)
    try:
        path = location_path(receiving_location_id, organization_id=org_id)
    except ValueError:
        raise CommandDenied(actor) from None
    active = StorageLocation.objects.filter(
        organization_id=org_id, pk=receiving_location_id, state="ACTIVE"
    ).exists()
    if not active or not _decide(actor, org_id, "manage_stock", path):
        raise CommandDenied(actor)


def _run(context, command_type, request, build):
    canonical_id(context["actor_id"])
    return run_command(
        organization_id=context["organization_id"],
        operation_id=context["operation_id"],
        command_type=command_type,
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(context["organization_id"], context["actor_id"]),
        prepare=build,
    )


def snapshot(row):
    return {field: getattr(row, field) for field in (*FIELDS, "active", "revision")}


def _write_event(receipt, actor, row, event_type):
    previous = SupplierEvent.objects.filter(supplier=row).order_by("-sequence").first()
    SupplierEvent.objects.create(
        organization_id=row.organization_id,
        supplier=row,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=snapshot(row),
        recorded_at=receipt.recorded_at,
    )


def _locked(org_id, supplier_id):
    row = (
        Supplier.objects.select_for_update().filter(organization_id=org_id, pk=supplier_id).first()
    )
    if row is None:
        raise CommandRefused("SUPPLIER_NOT_FOUND")
    return row


def _plan(supplier_id, apply, values):
    return Plan(
        response_body={"supplier_id": supplier_id},
        apply=apply,
        target_type="SUPPLIER",
        target_id=supplier_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


def create_supplier(*, values, receiving_location_id=None, **context):
    if receiving_location_id is not None:
        canonical_id(receiving_location_id)
    org_id = context["organization_id"]
    supplier_id = new_id()

    def build(actor):
        _require_create(actor, context, receiving_location_id)
        cleaned = _values(values)

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            key = name_key(cleaned["name"])
            if Supplier.objects.filter(organization_id=org_id, name_key=key).exists():
                raise CommandRefused("SUPPLIER_NAME_EXISTS")
            row = Supplier.objects.create(
                id=supplier_id, organization_id=org_id, name_key=key, **cleaned
            )
            _write_event(receipt, current, row, "CREATED")

        return _plan(
            supplier_id,
            apply,
            {"supplier_created": True, "while_receiving": receiving_location_id is not None},
        )

    return _run(
        context,
        "SUPPLIER_CREATE",
        {"values": values, "receiving_location_id": receiving_location_id},
        build,
    )


def update_supplier(*, supplier_id, revision, values, **context):
    canonical_id(supplier_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        cleaned = _values(values)
        expected = _revision(revision)

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            row = _locked(org_id, supplier_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if all(getattr(row, field) == value for field, value in cleaned.items()):
                raise CommandRefused("NO_CHANGE")
            key = name_key(cleaned["name"])
            if (
                Supplier.objects.filter(organization_id=org_id, name_key=key)
                .exclude(pk=row.pk)
                .exists()
            ):
                raise CommandRefused("SUPPLIER_NAME_EXISTS")
            for field, value in cleaned.items():
                setattr(row, field, value)
            row.name_key = key
            row.revision += 1
            row.save(update_fields=[*cleaned, "name_key", "revision"])
            _write_event(receipt, current, row, "UPDATED")

        return _plan(supplier_id, apply, {"supplier_updated": True})

    return _run(
        context,
        "SUPPLIER_UPDATE",
        {"supplier_id": supplier_id, "revision": revision, "values": values},
        build,
    )


def set_supplier_active(*, supplier_id, revision, active, **context):
    """Deactivate or reactivate a supplier; references to it are kept either way (CAT-8)."""
    canonical_id(supplier_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        expected = _revision(revision)
        if not isinstance(active, bool):
            raise CommandRefused("INVALID_ACTIVE_STATE")

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            row = _locked(org_id, supplier_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.active == active:
                raise CommandRefused("NO_CHANGE")
            row.active = active
            row.revision += 1
            row.save(update_fields=["active", "revision"])
            _write_event(receipt, current, row, "REACTIVATED" if active else "DEACTIVATED")

        return _plan(supplier_id, apply, {"active": active})

    return _run(
        context,
        "SUPPLIER_SET_ACTIVE",
        {"supplier_id": supplier_id, "revision": revision, "active": active},
        build,
    )
