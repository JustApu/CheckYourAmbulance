"""Audited catalog commands (SPEC 10.6 CAT-1 to CAT-5, issue #580).

Every write needs the agency-wide ``catalog`` grant at the agency root (IAZ-2, IAZ-4). Writes run
under the agency row lock, so the shared internal-id namespace (CAT-2) and the one-active-
assignment rule for barcodes (CAT-9) are checked without races; the database repeats both
checks. Each change appends a CatalogEvent with the complete post-change record (CAT-5).

Packaging units and their conversions are in cya.inventory.units (CAT-6, CAT-7, issue #581).

Edits the ledger constrains (the base unit, CAT-7, and the tracking mode and kind, PROP-1)
consult ``has_posted_transactions`` (issue #584). Lot and expiry policies may change at any time:
they apply to stock entering Inventory, and stock already held keeps its lot and expiry
(LOT-1, issue #585).
"""

import re

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    CATALOG_KINDS,
    CATALOG_POLICIES,
    CATALOG_TRACKING_MODES,
    CatalogBarcode,
    CatalogEvent,
    CatalogItem,
    CatalogVariant,
    UnitConversion,
)

MAX_INTERNAL_ID = 64
MAX_NAME = 200
MAX_UNIT = 40
MAX_CATEGORY = 100
MAX_TEXT = 2000
MAX_ALTERNATE_NAMES = 20
MAX_ATTRIBUTES = 10
MAX_ATTRIBUTE_NAME = 50
MAX_ATTRIBUTE_VALUE = 100
MAX_CODE = 128
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
CODE = re.compile(r"^[!-~]{1,128}$")
ITEM_FIELDS = (
    "internal_id",
    "name",
    "base_unit",
    "description",
    "category",
    "alternate_names",
    "notes",
    "kind",
    "tracking_mode",
    "lot_policy",
    "expiry_policy",
    "expiry_warning_days",
)
VARIANT_FIELDS = ("internal_id", "attributes", "lot_policy", "expiry_policy", "notes")


def has_posted_transactions(*, item_id=None, variant_id=None):
    """Whether any posted ledger line, or any asset, names this record (CAT-7, PROP-1; ledger,
    issue #584; assets, issue #611).

    An individually tracked item's assets are its transactions: once one exists, its tracking
    mode, kind and base unit are fixed and it cannot become a parent (CAT-2). The edit guards
    below call it under the agency lock, which every posting and asset command also takes.
    """
    from cya.inventory.ledger import has_posted_lines
    from cya.inventory.property import has_assets

    return has_posted_lines(item_id=item_id, variant_id=variant_id) or has_assets(
        item_id=item_id, variant_id=variant_id
    )


def effective_settings(item, variant=None):
    """The settings stock of this item or variant uses: a variant's null policy inherits (CAT-2)."""
    settings = {
        "kind": item.kind,
        "base_unit": item.base_unit,
        "tracking_mode": item.tracking_mode,
        "lot_policy": item.lot_policy,
        "expiry_policy": item.expiry_policy,
    }
    if variant is not None and item.kind == "INVENTORY":
        for field in ("lot_policy", "expiry_policy"):
            if getattr(variant, field) is not None:
                settings[field] = getattr(variant, field)
    return settings


def stock_targets(item):
    """Where stock of this item is held: each variant, or the item itself when it has none.

    A parent with variants is never stocked (CAT-2); non-inventory items are never stocked
    (CAT-1, CAT-4). Callers name the exact target; nothing is substituted (CAT-3).
    """
    if item.kind != "INVENTORY":
        return ()
    variants = tuple(item.variants.order_by("internal_id", "id"))
    return variants or (item,)


# Validation -------------------------------------------------------------------------------


def _text(value, *, limit, reason, required):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > limit or CONTROL.search(value.replace("\n", "")):
        raise CommandRefused(reason)
    value = value.strip()
    if required and not value:
        raise CommandRefused(reason)
    return value


def _line(value, *, limit, reason, required=True):
    value = _text(value, limit=limit, reason=reason, required=required)
    if "\n" in value or "\r" in value:
        raise CommandRefused(reason)
    return value


def _internal_id(value):
    value = _line(value, limit=MAX_INTERNAL_ID, reason="INVALID_INTERNAL_ID")
    if any(character.isspace() for character in value):
        raise CommandRefused("INVALID_INTERNAL_ID")
    return value


def _alternate_names(values):
    if values is None:
        return []
    if not isinstance(values, list | tuple) or len(values) > MAX_ALTERNATE_NAMES:
        raise CommandRefused("INVALID_ALTERNATE_NAMES")
    names = []
    for value in values:
        name = _line(value, limit=MAX_NAME, reason="INVALID_ALTERNATE_NAMES")
        if name.casefold() not in {existing.casefold() for existing in names}:
            names.append(name)
    return names


def _choice(value, choices, reason, *, allow_none=False):
    if value is None and allow_none:
        return None
    if not isinstance(value, str) or value not in choices:
        raise CommandRefused(reason)
    return value


def _warning_days(value):
    """An item's own expiration warning intervals (EXW-1): None uses Inventory's."""
    from cya.core.expiry_warnings import ExpiryWarningError, normalize

    if value is None:
        return None
    try:
        return normalize(value)
    except ExpiryWarningError:
        raise CommandRefused("INVALID_WARNING_DAYS") from None


def _item_values(values):
    if not isinstance(values, dict) or set(values) - set(ITEM_FIELDS):
        raise CommandRefused("INVALID_CATALOG_ITEM")
    kind = _choice(values.get("kind"), CATALOG_KINDS, "INVALID_CATALOG_KIND")
    cleaned = {
        "internal_id": _internal_id(values.get("internal_id")),
        "name": _line(values.get("name"), limit=MAX_NAME, reason="INVALID_CATALOG_NAME"),
        "base_unit": _line(values.get("base_unit"), limit=MAX_UNIT, reason="INVALID_BASE_UNIT"),
        "description": _text(
            values.get("description"), limit=MAX_TEXT, reason="INVALID_DESCRIPTION", required=False
        ),
        "category": _line(
            values.get("category"), limit=MAX_CATEGORY, reason="INVALID_CATEGORY", required=False
        ),
        "alternate_names": _alternate_names(values.get("alternate_names")),
        "notes": _text(values.get("notes"), limit=MAX_TEXT, reason="INVALID_NOTES", required=False),
        "kind": kind,
    }
    if kind == "INVENTORY":
        cleaned["tracking_mode"] = _choice(
            values.get("tracking_mode"), CATALOG_TRACKING_MODES, "INVALID_TRACKING_MODE"
        )
        cleaned["lot_policy"] = _choice(
            values.get("lot_policy"), CATALOG_POLICIES, "INVALID_POLICY"
        )
        cleaned["expiry_policy"] = _choice(
            values.get("expiry_policy"), CATALOG_POLICIES, "INVALID_POLICY"
        )
        cleaned["expiry_warning_days"] = _warning_days(values.get("expiry_warning_days"))
    else:
        # Non-stock items and services are never held in Inventory (CAT-1): no stock settings.
        if any(
            values.get(field) not in (None, "")
            for field in ("tracking_mode", "lot_policy", "expiry_policy", "expiry_warning_days")
        ):
            raise CommandRefused("SETTINGS_NEED_INVENTORY_KIND")
        cleaned.update(
            {
                "tracking_mode": None,
                "lot_policy": None,
                "expiry_policy": None,
                "expiry_warning_days": None,
            }
        )
    return cleaned


def _attributes(value):
    if not isinstance(value, dict) or not 1 <= len(value) <= MAX_ATTRIBUTES:
        raise CommandRefused("INVALID_VARIANT_ATTRIBUTES")
    cleaned = {}
    for name, attribute in value.items():
        key = _line(name, limit=MAX_ATTRIBUTE_NAME, reason="INVALID_VARIANT_ATTRIBUTES")
        if key.casefold() in {existing.casefold() for existing in cleaned}:
            raise CommandRefused("INVALID_VARIANT_ATTRIBUTES")
        cleaned[key] = _line(
            attribute, limit=MAX_ATTRIBUTE_VALUE, reason="INVALID_VARIANT_ATTRIBUTES"
        )
    return dict(sorted(cleaned.items(), key=lambda pair: pair[0].casefold()))


def _attribute_key(attributes):
    return tuple(sorted((key.casefold(), value.casefold()) for key, value in attributes.items()))


def _variant_values(values):
    if not isinstance(values, dict) or set(values) - set(VARIANT_FIELDS):
        raise CommandRefused("INVALID_CATALOG_VARIANT")
    return {
        "internal_id": _internal_id(values.get("internal_id")),
        "attributes": _attributes(values.get("attributes")),
        "lot_policy": _choice(
            values.get("lot_policy") or None, CATALOG_POLICIES, "INVALID_POLICY", allow_none=True
        ),
        "expiry_policy": _choice(
            values.get("expiry_policy") or None,
            CATALOG_POLICIES,
            "INVALID_POLICY",
            allow_none=True,
        ),
        "notes": _text(values.get("notes"), limit=MAX_TEXT, reason="INVALID_NOTES", required=False),
    }


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CommandRefused("INVALID_REVISION")
    return value


# Authorization, locking and history -------------------------------------------------------


def _require_catalog(actor, context):
    """Require the agency-wide catalog grant (IAZ-2) under the command's authorization."""
    roles = current_role_ids(actor.user)
    entries = current_entries(organization_id=context["organization_id"], role_ids=roles)
    if not resolve_access(
        role_ids=roles, permission="catalog", location_path=(None,), entries=entries
    ).allowed:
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


def _lock_agency(org_id):
    Organization.objects.select_for_update().get(pk=org_id)


def _locked_item(org_id, item_id):
    row = CatalogItem.objects.select_for_update().filter(organization_id=org_id, pk=item_id).first()
    if row is None:
        raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
    return row


def _locked_variant(org_id, item_id, variant_id):
    row = (
        CatalogVariant.objects.select_for_update()
        .filter(organization_id=org_id, item_id=item_id, pk=variant_id)
        .first()
    )
    if row is None:
        raise CommandRefused("CATALOG_VARIANT_NOT_FOUND")
    return row


def _internal_id_taken(org_id, internal_id, *, item_id=None, variant_id=None):
    items = CatalogItem.objects.filter(organization_id=org_id, internal_id=internal_id)
    variants = CatalogVariant.objects.filter(organization_id=org_id, internal_id=internal_id)
    if item_id is not None:
        items = items.exclude(pk=item_id)
    if variant_id is not None:
        variants = variants.exclude(pk=variant_id)
    return items.exists() or variants.exists()


def item_snapshot(row):
    return {
        "internal_id": row.internal_id,
        "name": row.name,
        "base_unit": row.base_unit,
        "description": row.description,
        "category": row.category,
        "alternate_names": list(row.alternate_names),
        "notes": row.notes,
        "kind": row.kind,
        "tracking_mode": row.tracking_mode,
        "lot_policy": row.lot_policy,
        "expiry_policy": row.expiry_policy,
        "expiry_warning_days": row.expiry_warning_days,
        "active": row.active,
        "revision": row.revision,
    }


def variant_snapshot(row):
    return {
        "internal_id": row.internal_id,
        "attributes": dict(row.attributes),
        "lot_policy": row.lot_policy,
        "expiry_policy": row.expiry_policy,
        "notes": row.notes,
        "active": row.active,
        "revision": row.revision,
    }


def barcode_snapshot(row):
    variant_id = str(row.variant_id) if row.variant_id else None
    unit_id = str(row.unit_conversion_id) if row.unit_conversion_id else None
    return {
        "code": row.code,
        "variant_id": variant_id,
        "unit_conversion_id": unit_id,
        "state": row.state,
    }


def _write_event(
    receipt,
    actor,
    item,
    event_type,
    snapshot,
    *,
    variant=None,
    barcode=None,
    supplier_item=None,
    unit_conversion=None,
):
    previous = CatalogEvent.objects.filter(item=item).order_by("-sequence").first()
    CatalogEvent.objects.create(
        organization_id=item.organization_id,
        item=item,
        variant=variant,
        barcode=barcode,
        supplier_item=supplier_item,
        unit_conversion=unit_conversion,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        snapshot=snapshot,
        recorded_at=receipt.recorded_at,
    )


def _plan(item_id, apply, values, **response):
    return Plan(
        response_body={"item_id": item_id, **response},
        apply=apply,
        target_type="CATALOG_ITEM",
        target_id=item_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


# Item commands ----------------------------------------------------------------------------


def create_item(*, values, **context):
    org_id = context["organization_id"]
    item_id = new_id()

    def build(actor):
        _require_catalog(actor, context)
        cleaned = _item_values(values)

        def apply(receipt, current):
            _lock_agency(org_id)
            if _internal_id_taken(org_id, cleaned["internal_id"]):
                raise CommandRefused("INTERNAL_ID_EXISTS")
            # CNT-1: no countable item (inventory stock that is not individual property) joins
            # an open count session that counts all items or its category (#598).
            if cleaned["kind"] == "INVENTORY" and cleaned.get("tracking_mode") != "INDIVIDUAL":
                from cya.inventory.counts import new_item_in_open_count

                if new_item_in_open_count(org_id, cleaned.get("category", "")):
                    raise CommandRefused("ITEM_IN_OPEN_COUNT")
            row = CatalogItem.objects.create(id=item_id, organization_id=org_id, **cleaned)
            _write_event(receipt, current, row, "ITEM_CREATED", item_snapshot(row))

        return _plan(item_id, apply, {"item_created": True, "kind": cleaned["kind"]})

    return _run(context, "CATALOG_ITEM_CREATE", {"values": values}, build)


def update_item(*, item_id, revision, values, **context):
    canonical_id(item_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        cleaned = _item_values(values)
        expected = _revision(revision)

        def apply(receipt, current):
            _lock_agency(org_id)
            row = _locked_item(org_id, item_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            changed = {field for field, value in cleaned.items() if getattr(row, field) != value}
            if not changed:
                raise CommandRefused("NO_CHANGE")
            if changed & {"base_unit", "tracking_mode", "kind"} and has_posted_transactions(
                item_id=row.pk
            ):
                # CAT-7: the base unit of an item with posted transactions cannot change;
                # PROP-1: nor its tracking mode, and so nor its kind.
                raise CommandRefused("ITEM_HAS_POSTED_TRANSACTIONS")
            if (
                "base_unit" in changed
                and UnitConversion.objects.filter(item=row, state="ACTIVE").exists()
            ):
                # Packaging units are counted in the base unit (CAT-6): retire them first.
                raise CommandRefused("BASE_UNIT_HAS_PACKAGING_UNITS")
            if cleaned["kind"] != "INVENTORY" and (
                row.variants.filter(lot_policy__isnull=False).exists()
                or row.variants.filter(expiry_policy__isnull=False).exists()
            ):
                raise CommandRefused("VARIANT_OVERRIDES_NEED_INVENTORY_KIND")
            # CNT-1: an open count session scoped to a category keeps the items it had when it
            # opened, so no item's category moves into or out of it (#598). Under the agency lock,
            # which opening and recording a count also take.
            if "category" in changed:
                from cya.inventory.counts import category_has_open_count

                if category_has_open_count(org_id, (row.category, cleaned["category"])):
                    raise CommandRefused("ITEM_IN_OPEN_COUNT")
            # CNT-1: nor does a covered item move into or out of the countable set (inventory
            # stock that is not individual property) while an open session covers it (#598).
            if changed & {"kind", "tracking_mode"}:
                from cya.inventory.counts import item_in_open_count

                if item_in_open_count(org_id, row.pk, (row.category, cleaned["category"])):
                    raise CommandRefused("ITEM_IN_OPEN_COUNT")
            if "internal_id" in changed and _internal_id_taken(
                org_id, cleaned["internal_id"], item_id=row.pk
            ):
                raise CommandRefused("INTERNAL_ID_EXISTS")
            for field, value in cleaned.items():
                setattr(row, field, value)
            row.revision += 1
            row.save(update_fields=[*cleaned, "revision"])
            _write_event(receipt, current, row, "ITEM_UPDATED", item_snapshot(row))

        return _plan(item_id, apply, {"item_updated": True})

    return _run(
        context,
        "CATALOG_ITEM_UPDATE",
        {"item_id": item_id, "revision": revision, "values": values},
        build,
    )


def set_item_active(*, item_id, revision, active, **context):
    """Deactivate or reactivate an item. Its history and stock stay readable (CAT-1)."""
    canonical_id(item_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        expected = _revision(revision)
        if not isinstance(active, bool):
            raise CommandRefused("INVALID_ACTIVE_STATE")

        def apply(receipt, current):
            _lock_agency(org_id)
            row = _locked_item(org_id, item_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.active == active:
                raise CommandRefused("NO_CHANGE")
            row.active = active
            row.revision += 1
            row.save(update_fields=["active", "revision"])
            _write_event(
                receipt,
                current,
                row,
                "ITEM_REACTIVATED" if active else "ITEM_DEACTIVATED",
                item_snapshot(row),
            )

        return _plan(item_id, apply, {"active": active})

    return _run(
        context,
        "CATALOG_ITEM_SET_ACTIVE",
        {"item_id": item_id, "revision": revision, "active": active},
        build,
    )


# Variant commands -------------------------------------------------------------------------


def _check_variant(org_id, item, cleaned, *, variant_id=None):
    if item.kind != "INVENTORY" and (cleaned["lot_policy"] or cleaned["expiry_policy"]):
        raise CommandRefused("VARIANT_OVERRIDES_NEED_INVENTORY_KIND")
    if _internal_id_taken(org_id, cleaned["internal_id"], variant_id=variant_id):
        raise CommandRefused("INTERNAL_ID_EXISTS")
    key = _attribute_key(cleaned["attributes"])
    siblings = item.variants.exclude(pk=variant_id) if variant_id else item.variants.all()
    if any(_attribute_key(sibling.attributes) == key for sibling in siblings):
        raise CommandRefused("VARIANT_ATTRIBUTES_EXIST")


def create_variant(*, item_id, values, **context):
    canonical_id(item_id)
    org_id = context["organization_id"]
    variant_id = new_id()

    def build(actor):
        _require_catalog(actor, context)
        cleaned = _variant_values(values)

        def apply(receipt, current):
            _lock_agency(org_id)
            item = _locked_item(org_id, item_id)
            # CNT-1: no variant is created for an item an open count session covers (all
            # items, that item, or its category): a variant is a new countable identity (#598).
            from cya.inventory.counts import item_in_open_count

            if item_in_open_count(org_id, item.pk, (item.category,)):
                raise CommandRefused("ITEM_IN_OPEN_COUNT")
            if not item.variants.exists() and has_posted_transactions(item_id=item.pk):
                # Stock is held as a variant or an item without variants, never a parent
                # (CAT-2): an item that already holds stock cannot become a parent.
                raise CommandRefused("ITEM_HAS_POSTED_TRANSACTIONS")
            _check_variant(org_id, item, cleaned)
            row = CatalogVariant.objects.create(
                id=variant_id, organization_id=org_id, item=item, **cleaned
            )
            _write_event(
                receipt, current, item, "VARIANT_CREATED", variant_snapshot(row), variant=row
            )

        return _plan(item_id, apply, {"variant_created": True}, variant_id=variant_id)

    return _run(context, "CATALOG_VARIANT_CREATE", {"item_id": item_id, "values": values}, build)


def update_variant(*, item_id, variant_id, revision, values, **context):
    canonical_id(item_id)
    canonical_id(variant_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        cleaned = _variant_values(values)
        expected = _revision(revision)

        def apply(receipt, current):
            _lock_agency(org_id)
            row = _locked_variant(org_id, item_id, variant_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if all(getattr(row, field) == value for field, value in cleaned.items()):
                raise CommandRefused("NO_CHANGE")
            _check_variant(org_id, row.item, cleaned, variant_id=row.pk)
            for field, value in cleaned.items():
                setattr(row, field, value)
            row.revision += 1
            row.save(update_fields=[*cleaned, "revision"])
            _write_event(
                receipt, current, row.item, "VARIANT_UPDATED", variant_snapshot(row), variant=row
            )

        return _plan(item_id, apply, {"variant_updated": True}, variant_id=variant_id)

    return _run(
        context,
        "CATALOG_VARIANT_UPDATE",
        {"item_id": item_id, "variant_id": variant_id, "revision": revision, "values": values},
        build,
    )


def set_variant_active(*, item_id, variant_id, revision, active, **context):
    canonical_id(item_id)
    canonical_id(variant_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)
        expected = _revision(revision)
        if not isinstance(active, bool):
            raise CommandRefused("INVALID_ACTIVE_STATE")

        def apply(receipt, current):
            _lock_agency(org_id)
            row = _locked_variant(org_id, item_id, variant_id)
            if row.revision != expected:
                raise CommandRefused("STALE_REVISION")
            if row.active == active:
                raise CommandRefused("NO_CHANGE")
            row.active = active
            row.revision += 1
            row.save(update_fields=["active", "revision"])
            _write_event(
                receipt,
                current,
                row.item,
                "VARIANT_REACTIVATED" if active else "VARIANT_DEACTIVATED",
                variant_snapshot(row),
                variant=row,
            )

        return _plan(item_id, apply, {"active": active}, variant_id=variant_id)

    return _run(
        context,
        "CATALOG_VARIANT_SET_ACTIVE",
        {"item_id": item_id, "variant_id": variant_id, "revision": revision, "active": active},
        build,
    )


# Barcode commands -------------------------------------------------------------------------


def add_barcode(*, item_id, code, variant_id=None, unit_conversion_id=None, **context):
    """Assign a code to an item or variant, optionally for one of its packaging units (CAT-9)."""
    canonical_id(item_id)
    if variant_id is not None:
        canonical_id(variant_id)
    if unit_conversion_id is not None:
        canonical_id(unit_conversion_id)
    org_id = context["organization_id"]
    barcode_id = new_id()

    def build(actor):
        _require_catalog(actor, context)
        if not isinstance(code, str) or not CODE.match(code.strip()):
            raise CommandRefused("INVALID_BARCODE")
        value = code.strip()
        from cya.inventory import scanning

        # A code of the label form would read as a label, never as this barcode (CAT-9).
        if scanning.reserved(value):
            raise CommandRefused("BARCODE_RESERVED")

        def apply(receipt, current):
            _lock_agency(org_id)
            item = _locked_item(org_id, item_id)
            variant = None
            if variant_id is not None:
                variant = _locked_variant(org_id, item.pk, variant_id)
            # CAT-9: a code assigned to two records is refused when assigned.
            unit = None
            if unit_conversion_id is not None:
                unit = _available_unit(org_id, item, variant, unit_conversion_id)
            # A GTIN also matches its equivalent 8-, 12-, 13- and 14-digit forms when scanned.
            if scanning.assigned_elsewhere(org_id, value):
                raise CommandRefused("BARCODE_ASSIGNED")
            row = CatalogBarcode.objects.create(
                id=barcode_id,
                organization_id=org_id,
                item=item,
                variant=variant,
                code=value,
                active_code=value,
                unit_conversion=unit,
            )
            _write_event(
                receipt,
                current,
                item,
                "BARCODE_ADDED",
                barcode_snapshot(row),
                variant=variant,
                barcode=row,
            )

        return _plan(item_id, apply, {"barcode_added": True}, barcode_id=barcode_id)

    request = {"item_id": item_id, "variant_id": variant_id, "code": code}
    if unit_conversion_id is not None:
        request["unit_conversion_id"] = unit_conversion_id
    return _run(context, "CATALOG_BARCODE_ADD", request, build)


def _available_unit(org_id, item, variant, unit_conversion_id):
    """The locked packaging unit a new barcode names: an active unit this item or variant uses,
    its own or, unless the variant replaces it, the item's (CAT-2, CAT-6)."""
    row = (
        UnitConversion.objects.select_for_update()
        .filter(organization_id=org_id, item=item, pk=unit_conversion_id)
        .first()
    )
    if row is None:
        raise CommandRefused("UNIT_NOT_FOUND")
    variant_id = variant.pk if variant is not None else None
    replaced = (
        row.variant_id is None
        and variant is not None
        and UnitConversion.objects.filter(
            item=item, variant=variant, active_unit_key=row.unit_key
        ).exists()
    )
    if row.state != "ACTIVE" or row.variant_id not in {None, variant_id} or replaced:
        raise CommandRefused("UNIT_NOT_AVAILABLE")
    return row


def retire_barcode(*, item_id, barcode_id, **context):
    canonical_id(item_id)
    canonical_id(barcode_id)
    org_id = context["organization_id"]

    def build(actor):
        _require_catalog(actor, context)

        def apply(receipt, current):
            _lock_agency(org_id)
            item = _locked_item(org_id, item_id)
            row = (
                CatalogBarcode.objects.select_for_update()
                .filter(organization_id=org_id, item=item, pk=barcode_id)
                .first()
            )
            if row is None:
                raise CommandRefused("BARCODE_NOT_FOUND")
            if row.state != "ACTIVE":
                raise CommandRefused("NO_CHANGE")
            row.state = "RETIRED"
            row.active_code = None
            row.save(update_fields=["state", "active_code"])
            _write_event(
                receipt,
                current,
                item,
                "BARCODE_RETIRED",
                barcode_snapshot(row),
                variant=row.variant,
                barcode=row,
            )

        return _plan(item_id, apply, {"barcode_retired": True}, barcode_id=barcode_id)

    return _run(
        context,
        "CATALOG_BARCODE_RETIRE",
        {"item_id": item_id, "barcode_id": barcode_id},
        build,
    )
