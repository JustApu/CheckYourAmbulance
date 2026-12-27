"""Audited supplier-directory commands (SPEC 10.6 CAT-8, issue #582).

Suppliers are shared records (INVM-2): managing them needs the agency-wide ``catalog`` grant at
the agency root (IAZ-2), from any page, the receiving page included: manage stock alone never
adds one (CAT-8, owner decision 2026-12-16, issue #670). Suppliers are never deleted: an inactive supplier stays
readable and every reference to it is kept. Each change appends a SupplierEvent with the
complete post-change record. Creating inserts the row (the database admits it only while its
create command runs) and then its CREATED event; every other
change writes its event first and then updates the row, because migration
``0032_supplier_rules`` lets a row change only to the snapshot of its supplier's latest event, at
the next revision (issue #675).
"""

import datetime
import re
import unicodedata
from zoneinfo import ZoneInfo

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import catalog, costs
from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    CatalogSupplierItem,
    Supplier,
    SupplierEvent,
    SupplierQuote,
)
from cya.routing.modules import MAINTENANCE, SUPPLIER_DIRECTORY, module_is_subscribed

# The directory itself; an item's suppliers and prices stay Inventory's (CAT-8).
DIRECTORY_COMMANDS = frozenset({"SUPPLIER_CREATE", "SUPPLIER_UPDATE", "SUPPLIER_SET_ACTIVE"})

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
# Whether the supplier does maintenance work (MVN-1). A caller that does not name it leaves it as it
# is: imports and the receiving page's form know nothing of it. Naming it is refused while the
# agency has no maintenance module (AC-57(3)); a mark set before stays as it is.
VENDOR = "service_vendor"
CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
WEBSITE = re.compile(r"^https?://[^\s]+$", re.IGNORECASE)


def name_key(name):
    """The agency-unique matching key for a supplier name (IRP-4 matches suppliers by name).

    Whitespace runs collapse, the text is NFC-normalized (a composed and a decomposed accent are
    the same name) and case-folded. The column compares bytes (``utf8mb4_bin``), so accents still
    distinguish names: *Cafe* and *Café* are two suppliers.
    """
    return unicodedata.normalize("NFC", " ".join(name.split())).casefold()


# Case folding can lengthen a name (ß folds to ss), so the key column holds three characters per
# name character; a key that would still not fit is refused rather than failing in the database.
MAX_NAME_KEY = 600


def _values(values):
    known = {*FIELDS, VENDOR} if module_is_subscribed(MAINTENANCE) else set(FIELDS)
    if not isinstance(values, dict) or set(values) - known:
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
    if len(name_key(cleaned["name"])) > MAX_NAME_KEY:
        raise CommandRefused("INVALID_SUPPLIER_NAME")
    if cleaned["email"] and not EMAIL.match(cleaned["email"]):
        raise CommandRefused("INVALID_SUPPLIER_EMAIL")
    if cleaned["website"] and not WEBSITE.match(cleaned["website"]):
        raise CommandRefused("INVALID_SUPPLIER_WEBSITE")
    if VENDOR in values:
        if not isinstance(values[VENDOR], bool):
            raise CommandRefused("INVALID_SUPPLIER_SERVICE_VENDOR")
        cleaned[VENDOR] = values[VENDOR]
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


def _run(context, command_type, request, build):
    canonical_id(context["actor_id"])
    if command_type in DIRECTORY_COMMANDS:
        # Both maintenance modules use the directory too (SPEC 19.0.0 MNT-9, issue #805).
        build.cya_module = SUPPLIER_DIRECTORY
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
    """The complete record after a change: the fields, the service vendor mark, name_key, active and
    revision. The database
    binds every key to the row (``0032_supplier_rules``), name_key included, so a change cannot
    commit a matching key its history does not record (issue #675). Events written before #675
    have no name_key, and those before #809 no service_vendor."""
    keys = (*FIELDS, VENDOR, "name_key", "active", "revision")
    return {field: getattr(row, field) for field in keys}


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


# What anyone with a maintenance permission may see of a service vendor (MAZ-5). The account number,
# the notes and prices stay with those who manage the catalog.
VENDOR_CONTACT = ("name", "contact_person", "email", "phone", "address", "website")


def service_vendors(organization_id):
    """The agency's service vendors by name, those in use first, as plain contact records."""
    rows = Supplier.objects.filter(organization_id=organization_id, service_vendor=True)
    return [
        {**row, "id": str(row["id"])}
        for row in rows.order_by("-active", "name", "id").values("id", "active", *VENDOR_CONTACT)
    ]


def hold_vendor(organization_id, supplier_id):
    return (
        Supplier.objects.select_for_update()
        .filter(organization_id=organization_id, pk=supplier_id)
        .values("active", "service_vendor")
        .first()
    )


def vendor_names(organization_id, supplier_ids):
    rows = Supplier.objects.filter(organization_id=organization_id, pk__in=supplier_ids)
    return {str(supplier_id): name for supplier_id, name in rows.values_list("id", "name")}


def create_supplier(*, values, **context):
    org_id = context["organization_id"]
    supplier_id = new_id()

    def build(actor):
        _require_catalog(actor, context)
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
            {"supplier_created": True},
        )

    return _run(
        context,
        "SUPPLIER_CREATE",
        {"values": values},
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
            _write_event(receipt, current, row, "UPDATED")
            row.save(update_fields=[*cleaned, "name_key", "revision"])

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
            _write_event(receipt, current, row, "REACTIVATED" if active else "DEACTIVATED")
            row.save(update_fields=["active", "revision"])

        return _plan(supplier_id, apply, {"active": active})

    return _run(
        context,
        "SUPPLIER_SET_ACTIVE",
        {"supplier_id": supplier_id, "revision": revision, "active": active},
        build,
    )


# An item's suppliers (CAT-8). Each link names a catalog item or one of its variants, an active
# supplier and the supplier's item code. These are catalog changes: they need the catalog grant,
# are audited against the CATALOG_ITEM target and appear in the item's history. Quoted prices
# are not part of the link: they are dated SupplierQuote entries behind the financial grants.
ITEM_CODE_LIMIT = 100


def _item_code(value):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > ITEM_CODE_LIMIT:
        raise CommandRefused("INVALID_SUPPLIER_ITEM_CODE")
    value = value.strip()
    if CONTROL.search(value) or "\n" in value:
        raise CommandRefused("INVALID_SUPPLIER_ITEM_CODE")
    return value


def supplier_item_snapshot(row):
    return {
        "supplier_item_id": str(row.pk),
        "supplier_id": str(row.supplier_id),
        "supplier_name": row.supplier.name,
        "variant_id": str(row.variant_id) if row.variant_id else None,
        "supplier_item_code": row.supplier_item_code,
        "active": row.active,
        "revision": row.revision,
    }


def _locked_supplier_item(org_id, item_id, supplier_item_id):
    row = (
        CatalogSupplierItem.objects.select_for_update()
        .select_related("supplier", "variant")
        .filter(organization_id=org_id, item_id=item_id, pk=supplier_item_id)
        .first()
    )
    if row is None:
        raise CommandRefused("SUPPLIER_ITEM_NOT_FOUND")
    return row


def add_supplier_item(*, item_id, supplier_id, supplier_item_code="", variant_id=None, **context):
    canonical_id(item_id)
    canonical_id(supplier_id)
    if variant_id is not None:
        canonical_id(variant_id)
    org_id = context["organization_id"]
    link_id = new_id()

    def build(actor):
        _require_catalog(actor, context)
        code = _item_code(supplier_item_code)

        def apply(receipt, current):
            catalog._lock_agency(org_id)
            item = catalog._locked_item(org_id, item_id)
            variant = catalog._locked_variant(org_id, item_id, variant_id) if variant_id else None
            supplier = Supplier.objects.filter(organization_id=org_id, pk=supplier_id).first()
            if supplier is None:
                raise CommandRefused("SUPPLIER_NOT_FOUND")
            if not supplier.active:
                raise CommandRefused("SUPPLIER_INACTIVE")
            key = str(variant.pk) if variant else ""
            if CatalogSupplierItem.objects.filter(
                organization_id=org_id, supplier=supplier, item=item, variant_key=key
            ).exists():
                raise CommandRefused("SUPPLIER_ITEM_EXISTS")
            row = CatalogSupplierItem.objects.create(
                id=link_id,
                organization_id=org_id,
                item=item,
                variant=variant,
                variant_key=key,
                supplier=supplier,
                supplier_item_code=code,
            )
            catalog._write_event(
                receipt,
                current,
                item,
                "SOURCE_ADDED",
                supplier_item_snapshot(row),
                variant=variant,
                supplier_item=row,
            )

        return catalog._plan(
            item_id, apply, {"supplier_item_added": True}, supplier_item_id=link_id
        )

    return _run(
        context,
        "CATALOG_SOURCE_ADD",
        {
            "item_id": item_id,
            "supplier_id": supplier_id,
            "variant_id": variant_id,
            "supplier_item_code": supplier_item_code,
        },
        build,
    )


def update_supplier_item(*, item_id, supplier_item_id, revision, supplier_item_code, **context):
    canonical_id(item_id)
    canonical_id(supplier_item_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        code = _item_code(supplier_item_code)
        expected = _revision(revision)

        def apply(receipt, current):
            catalog._lock_agency(org_id)
            item = catalog._locked_item(org_id, item_id)
            row = _locked_supplier_item(org_id, item_id, supplier_item_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.supplier_item_code == code:
                raise CommandRefused("NO_CHANGE")
            row.supplier_item_code = code
            row.revision += 1
            row.save(update_fields=["supplier_item_code", "revision"])
            catalog._write_event(
                receipt,
                current,
                item,
                "SOURCE_UPDATED",
                supplier_item_snapshot(row),
                variant=row.variant,
                supplier_item=row,
            )

        return catalog._plan(item_id, apply, {"supplier_item_updated": True})

    return _run(
        context,
        "CATALOG_SOURCE_UPDATE",
        {
            "item_id": item_id,
            "supplier_item_id": supplier_item_id,
            "revision": revision,
            "supplier_item_code": supplier_item_code,
        },
        build,
    )


def set_supplier_item_active(*, item_id, supplier_item_id, revision, active, **context):
    canonical_id(item_id)
    canonical_id(supplier_item_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        expected = _revision(revision)
        if not isinstance(active, bool):
            raise CommandRefused("INVALID_ACTIVE_STATE")

        def apply(receipt, current):
            catalog._lock_agency(org_id)
            item = catalog._locked_item(org_id, item_id)
            row = _locked_supplier_item(org_id, item_id, supplier_item_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.active == active:
                raise CommandRefused("NO_CHANGE")
            if active and not row.supplier.active:
                raise CommandRefused("SUPPLIER_INACTIVE")
            row.active = active
            row.revision += 1
            row.save(update_fields=["active", "revision"])
            catalog._write_event(
                receipt,
                current,
                item,
                "SOURCE_REACTIVATED" if active else "SOURCE_DEACTIVATED",
                supplier_item_snapshot(row),
                variant=row.variant,
                supplier_item=row,
            )

        return catalog._plan(item_id, apply, {"active": active})

    return _run(
        context,
        "CATALOG_SOURCE_SET_ACTIVE",
        {
            "item_id": item_id,
            "supplier_item_id": supplier_item_id,
            "revision": revision,
            "active": active,
        },
        build,
    )


# Quoted prices (CAT-8). A quote is a price per base unit with the date it was quoted; a new quote
# is a new entry and earlier ones are kept. Quotes are financial data (IAZ-2): adding one needs
# financial manage at the agency root and reading them needs financial view there. They are not
# catalog events, so the catalog history, which catalog users read, shows no price.


def may_at_root(user, permission):
    """Whether ``user`` holds an Inventory ``permission`` at the agency root."""
    if not user.active or not user.organization.active:
        return False
    roles = current_role_ids(user)
    entries = current_entries(organization_id=user.organization_id, role_ids=roles)
    return resolve_access(
        role_ids=roles, permission=permission, location_path=(None,), entries=entries
    ).allowed


def _price(value):
    try:
        price = costs.parse_cost(value)
    except CommandRefused:
        raise CommandRefused("INVALID_PRICE") from None
    if price is None:
        raise CommandRefused("INVALID_PRICE")
    return price


def _quote_date(value):
    if isinstance(value, datetime.datetime):
        raise CommandRefused("INVALID_QUOTE_DATE")
    if isinstance(value, datetime.date):
        return value
    if not isinstance(value, str):
        raise CommandRefused("INVALID_QUOTE_DATE")
    try:
        return datetime.date.fromisoformat(value.strip())
    except ValueError:
        raise CommandRefused("INVALID_QUOTE_DATE") from None


def add_quoted_price(*, item_id, supplier_item_id, price, quoted_on, **context):
    """Add a supplier's quoted price per base unit, dated ``quoted_on`` (CAT-8, IAZ-2)."""
    canonical_id(item_id)
    canonical_id(supplier_item_id)
    org_id = context["organization_id"]

    def build(actor):
        if not _decide(actor, org_id, "financial_manage", (None,)):
            raise CommandDenied(actor)
        amount = _price(price)
        day = _quote_date(quoted_on)

        def apply(receipt, current):
            catalog._lock_agency(org_id)
            row = _locked_supplier_item(org_id, item_id, supplier_item_id)
            zone = ZoneInfo(current.user.organization.station_zone)
            if day > receipt.recorded_at.astimezone(zone).date():
                raise CommandRefused("QUOTE_DATE_IN_FUTURE")
            previous = SupplierQuote.objects.filter(supplier_item=row).order_by("-sequence").first()
            SupplierQuote.objects.create(
                organization_id=org_id,
                supplier_item=row,
                sequence=(previous.sequence if previous else 0) + 1,
                price=amount,
                quoted_on=day,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )

        # The audit records that a price was added, not the price.
        return catalog._plan(
            item_id, apply, {"quoted_price_added": True}, supplier_item_id=supplier_item_id
        )

    return _run(
        context,
        "CATALOG_QUOTE_ADD",
        {
            "item_id": item_id,
            "supplier_item_id": supplier_item_id,
            "price": None if price is None else str(price),
            "quoted_on": quoted_on.isoformat()
            if isinstance(quoted_on, datetime.date)
            else quoted_on,
        },
        build,
    )
