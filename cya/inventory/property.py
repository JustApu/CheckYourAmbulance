"""Accountable property: individually tracked assets (SPEC 10.13 PROP-1 to PROP-3, INVM-3, CST-3,
CST-5, STO-2; issue #611).

**Tracking modes (PROP-1, INVM-3).** A catalog item is consumable, returnable quantity or
individually tracked. Only an individually tracked item has assets; the ledger never holds it as
stock (``ITEM_IS_ASSET``). Returnable quantities are ledger stock until assigned (#613). The mode
cannot change once the item has posted transactions or an asset (``catalog.has_posted_transactions``).

**The asset (PROP-2, PROP-3).** An asset has an agency-unique asset id (``asset_tag``) and an
optional serial number, make, model, barcode, acquisition cost and date, condition and status,
and its full history (``PropertyAssetEvent``). Its identity is a shared record that the asset
work of milestone M11 will attach to. Three things are recorded separately and change on their
own, each by its own command (PROP-2):

- its **physical location**: a storage location, or none;
- its **custodian**: the recipient who has it, or none;
- its **responsible party**: the recipient accountable for it, or none.

Its **home location** is the storage location it belongs to. It scopes the ``property`` grant
(IAZ-2) wherever the asset is, and the financial grants for its cost (CST-3).

**Attachment (PROP-3).** An asset may be attached to another asset. A chain that would make an
asset part of itself is refused (``ASSET_CYCLE``); the database refuses it again.

**Status and outstanding property (INVM-3, CST-5).** An asset is in service, out of service,
permanently issued, retired or written off. Only in service and out of service are
*outstanding*: counted as accountable and valued (``outstanding``). A permanent issue is an
assignment (PROP-6, #613, ``cya.inventory.assignment``): the status command neither sets nor
clears it (``PERMANENT_ISSUE_VIA_ASSIGNMENT``). Retiring and writing off are outcomes of property
incidents (PROP-12, #617, ``cya.inventory.incidents``); this module refuses them
(``STATUS_NOT_AVAILABLE``). A retired or written-off asset changes no further except its home
location and cost (``ASSET_CLOSED``).

**Condition (PROP-12, #617).** An asset's condition is one of the agency's condition values
(``cya.inventory.conditions``), or none. It is recorded by its own command, and optionally when
the asset is added, moved, assigned or returned, each time as a CONDITION_CHANGED event of that
command.

**Permissions.** Every command needs ``property`` at the asset's home location; re-homing needs it
at both homes, and attaching at both assets' homes. Entering or correcting the acquisition cost
also needs ``financial_manage`` there, and a correction needs a reason (CST-3, LCR-1). Reading the
cost needs ``financial_view`` there: property access alone shows no cost, and the audit snapshot
never carries it.

Writes run under the agency row lock, check a revision (``STALE_REVISION``), update the asset and
append its event with the asset as the command left it. The database repeats the identity,
uniqueness, attachment and history rules.
"""

import datetime
import re
from dataclasses import dataclass
from decimal import Decimal
from zoneinfo import ZoneInfo

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory import conditions, scanning
from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.commands import authorizer
from cya.inventory.costs import CENT, MAX_REASON, parse_cost
from cya.inventory.models import (
    PROPERTY_OUTSTANDING_STATUSES,
    CatalogItem,
    CatalogVariant,
    PropertyAsset,
    PropertyAssetEvent,
    Recipient,
    StorageLocation,
)

FIELDS = {
    # field: (limit, required)
    "asset_tag": (64, True),
    "serial_number": (100, False),
    "make": (100, False),
    "model_name": (100, False),
}
VALUE_KEYS = frozenset({*FIELDS, "barcode", "acquired_on"})
VALUE_KEYS = frozenset({*VALUE_KEYS, "name", "category"})
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
CODE = re.compile(r"^[!-~]{1,128}$")
# PERMANENTLY_ISSUED stays a known status so the command names its own refusal for it.
SETTABLE_STATUSES = ("IN_SERVICE", "OUT_OF_SERVICE", "PERMANENTLY_ISSUED")
CLOSED_STATUSES = ("RETIRED", "WRITTEN_OFF")
MAX_CHAIN = 10000


# Access ---------------------------------------------------------------------------------------


class Access:
    """One user's decisions for one request, per permission and location, loaded once."""

    def __init__(self, user):
        self.user = user
        self.organization_id = user.organization_id
        if user.active and user.organization.active:
            self.roles = current_role_ids(user)
            self.entries = current_entries(
                organization_id=user.organization_id, role_ids=self.roles
            )
        else:
            self.roles, self.entries = frozenset(), ()
        self.parents = None
        self.decisions = {}

    def _path(self, location_id):
        if self.parents is None:
            self.parents = {
                str(pk): (str(parent) if parent else None)
                for pk, parent in StorageLocation.objects.filter(
                    organization_id=self.organization_id
                ).values_list("pk", "parent_id")
            }
        path, seen, current = [], set(), None if location_id is None else str(location_id)
        while current is not None:
            if current in seen or current not in self.parents:
                raise ValueError("invalid location hierarchy")
            seen.add(current)
            path.append(current)
            current = self.parents[current]
        return (*path, None)

    def allows(self, permission, location_id):
        key = (permission, None if location_id is None else str(location_id))
        if key not in self.decisions:
            self.decisions[key] = bool(self.roles) and (
                resolve_access(
                    role_ids=self.roles,
                    permission=permission,
                    location_path=self._path(location_id),
                    entries=self.entries,
                ).allowed
            )
        return self.decisions[key]

    def locations(self, permission):
        """The ids of the locations where the user holds ``permission``."""
        self._path(None)
        return {pk for pk in self.parents if self.allows(permission, pk)}

    def anywhere(self, permission):
        """Whether the user holds ``permission`` at the agency root or at some location."""
        return self.allows(permission, None) or bool(self.locations(permission))


# Validation -----------------------------------------------------------------------------------


def _text(field, value, limit, required):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > limit or CONTROL.search(value):
        raise CommandRefused(f"INVALID_ASSET_{field.upper()}")
    value = " ".join(value.split())
    if required and not value:
        raise CommandRefused(f"INVALID_ASSET_{field.upper()}")
    return value


def _barcode(value):
    """None (no barcode) or a printable ASCII code that would not read as a label (CAT-9)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str) or not CODE.match(value.strip()):
        raise CommandRefused("INVALID_ASSET_BARCODE")
    if scanning.reserved(value.strip()):
        raise CommandRefused("BARCODE_RESERVED")
    return value.strip()


def _date(value):
    if value is None or value == "":
        return None
    if isinstance(value, datetime.datetime):
        raise CommandRefused("INVALID_ASSET_ACQUIRED_ON")
    if isinstance(value, datetime.date):
        return value
    if not isinstance(value, str):
        raise CommandRefused("INVALID_ASSET_ACQUIRED_ON")
    try:
        return datetime.date.fromisoformat(value.strip())
    except ValueError:
        raise CommandRefused("INVALID_ASSET_ACQUIRED_ON") from None


def _values(values):
    if not isinstance(values, dict) or set(values) - VALUE_KEYS:
        raise CommandRefused("INVALID_ASSET")
    cleaned = {
        field: _text(field, values.get(field), limit, required)
        for field, (limit, required) in FIELDS.items()
    }
    cleaned["name"] = None if "name" not in values else _text("name", values.get("name"), 200, True)
    cleaned["category"] = (
        None if "category" not in values else _text("category", values.get("category"), 100, False)
    )
    cleaned["barcode"] = _barcode(values.get("barcode"))
    cleaned["acquired_on"] = _date(values.get("acquired_on"))
    return cleaned


def _revision(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise CommandRefused("INVALID_REVISION")
    return value


def _reason(value, *, required):
    if value is None:
        value = ""
    if not isinstance(value, str) or len(value) > MAX_REASON:
        raise CommandRefused("INVALID_REASON")
    value = value.strip()
    if required and not value:
        raise CommandRefused("REASON_REQUIRED")
    return value


def _optional_id(value):
    return None if value is None else canonical_id(value)


# Writing --------------------------------------------------------------------------------------


def snapshot(row):
    """The identity and descriptive fields an event keeps; never the cost (CST-3)."""
    return {
        "asset_tag": row.asset_tag,
        "item_id": str(row.item_id) if row.item_id else None,
        "variant_id": str(row.variant_id) if row.variant_id else None,
        "name": row.name,
        "category": row.category,
        "serial_number": row.serial_number,
        "make": row.make,
        "model_name": row.model_name,
        "barcode": row.barcode,
        "acquired_on": row.acquired_on.isoformat() if row.acquired_on else None,
        "revision": row.revision,
    }


def record_event(receipt, actor, row, event_type, reason=""):
    """Append the asset's next event, recording ``row`` as ``receipt``'s command leaves it."""
    previous = PropertyAssetEvent.objects.filter(asset=row).order_by("-sequence").first()
    PropertyAssetEvent.objects.create(
        organization_id=row.organization_id,
        asset=row,
        command=receipt,
        actor_user=actor.user,
        actor_roles_at_time=list(actor.roles),
        actor_custom_roles_at_time=sorted(current_custom_role_ids(actor.user)),
        sequence=(previous.sequence if previous else 0) + 1,
        event_type=event_type,
        status=row.status,
        home_location_id=row.home_location_id,
        location_id=row.location_id,
        place_kind=row.place_kind,
        place_vehicle_id=row.place_vehicle_id,
        place_name=row.place_name,
        custodian_id=row.custodian_id,
        responsible_id=row.responsible_id,
        parent_id=row.parent_id,
        acquisition_cost=row.acquisition_cost,
        condition_id=row.condition_id,
        snapshot=snapshot(row),
        reason=reason,
        recorded_at=receipt.recorded_at,
    )


def _save(receipt, actor, row, fields, event_type, reason=""):
    # The event comes first, recording the row as the change leaves it at the next revision; the
    # database then lets the row change only to its latest event (PROP-2, AUD-1).
    row.revision += 1
    record_event(receipt, actor, row, event_type, reason)
    row.save(update_fields=[*fields, "revision"])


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


def _plan(asset_id, apply, values, response=None):
    return Plan(
        response_body={"asset_id": asset_id, **(response or {})},
        apply=apply,
        target_type="PROPERTY_ASSET",
        target_id=asset_id,
        new_snapshot={"schema_version": 1, "values": values},
    )


def _lock(org_id):
    Organization.objects.select_for_update().get(pk=org_id)


def _asset(org_id, asset_id, *, lock=False):
    rows = PropertyAsset.objects.filter(
        organization_id=org_id,
        pk=asset_id,
        item__isnull=False,
        home_location__isnull=False,
    )
    row = (rows.select_for_update() if lock else rows).first()
    if row is None:
        raise CommandRefused("ASSET_NOT_FOUND")
    return row


def _location_exists(org_id, location_id, code):
    if not StorageLocation.objects.filter(organization_id=org_id, pk=location_id).exists():
        raise CommandRefused(code)


def _require(actor, permission, *location_ids):
    access = Access(actor.user)
    for location_id in location_ids:
        if not access.allows(permission, location_id):
            raise CommandDenied(actor)


def _home(org_id, location_id):
    """An active storage location that property may belong to (not the in-transit place)."""
    row = StorageLocation.objects.filter(organization_id=org_id, pk=location_id).first()
    if row is None or row.state != "ACTIVE" or row.kind == "IN_TRANSIT":
        raise CommandRefused("HOME_LOCATION_INVALID")
    return row


def _place(org_id, location_id):
    """None, or an active storage location an asset may physically be at."""
    if location_id is None:
        return None
    row = StorageLocation.objects.filter(organization_id=org_id, pk=location_id).first()
    if row is None or row.state != "ACTIVE":
        raise CommandRefused("LOCATION_INVALID")
    return row


def _recipient(org_id, recipient_id):
    """None, or an active recipient (PROP-4: an inactive one keeps what they have)."""
    if recipient_id is None:
        return None
    row = Recipient.objects.filter(organization_id=org_id, pk=recipient_id).first()
    if row is None:
        raise CommandRefused("RECIPIENT_NOT_FOUND")
    if not row.active:
        raise CommandRefused("RECIPIENT_INACTIVE")
    return row


def _today(actor, receipt):
    return receipt.recorded_at.astimezone(ZoneInfo(actor.user.organization.station_zone)).date()


def _check_identity(org_id, cleaned, *, exclude=None):
    """The asset id is unique in the agency and the barcode names one record (CAT-9)."""
    others = PropertyAsset.objects.filter(organization_id=org_id)
    if exclude is not None:
        others = others.exclude(pk=exclude)
    if others.filter(asset_tag=cleaned["asset_tag"]).exists():
        raise CommandRefused("ASSET_TAG_EXISTS")
    code = cleaned["barcode"]
    if code is not None:
        forms = scanning.code_forms(code)
        if others.filter(barcode__in=forms).exists() or scanning.catalog_assigns(org_id, code):
            raise CommandRefused("BARCODE_ASSIGNED")


def _open(row):
    if row.status in CLOSED_STATUSES:
        raise CommandRefused("ASSET_CLOSED")


def _stale(row, expected):
    if row.revision != expected:
        raise CommandRefused("STALE_REVISION")


# Commands -------------------------------------------------------------------------------------


def create_asset(
    *,
    item_id,
    home_location_id,
    values,
    variant_id=None,
    location_id=None,
    acquisition_cost=None,
    condition_id=None,
    **context,
):
    """Add an asset of an individually tracked item (PROP-1, PROP-2) at its home location, with
    an active condition value of the agency or none (PROP-12)."""
    canonical_id(item_id)
    canonical_id(home_location_id)
    _optional_id(variant_id)
    _optional_id(location_id)
    org_id = context["organization_id"]
    asset_id = new_id()

    def build(actor):
        cleaned = _values(values)
        cost = parse_cost(acquisition_cost)
        _location_exists(org_id, home_location_id, "HOME_LOCATION_INVALID")
        _require(actor, "property", home_location_id)
        if cost is not None:
            _require(actor, "financial_manage", home_location_id)

        def apply(receipt, current):
            _lock(org_id)
            item = CatalogItem.objects.filter(organization_id=org_id, pk=item_id).first()
            if item is None:
                raise CommandRefused("ITEM_NOT_FOUND")
            if item.kind != "INVENTORY" or item.tracking_mode != "INDIVIDUAL":
                raise CommandRefused("ITEM_NOT_INDIVIDUAL")
            if not item.active:
                raise CommandRefused("ITEM_INACTIVE")
            cleaned["name"] = cleaned["name"] or item.name
            if cleaned["category"] is None:
                cleaned["category"] = item.category
            variant = None
            if variant_id is not None:
                variant = CatalogVariant.objects.filter(
                    organization_id=org_id, item=item, pk=variant_id
                ).first()
                if variant is None:
                    raise CommandRefused("VARIANT_NOT_FOUND")
                if not variant.active:
                    raise CommandRefused("VARIANT_INACTIVE")
            elif item.variants.exists():
                # Units are held as a variant, never as a parent (CAT-2).
                raise CommandRefused("VARIANT_REQUIRED")
            home = _home(org_id, home_location_id)
            place = _place(org_id, location_id)
            if cleaned["acquired_on"] and cleaned["acquired_on"] > _today(current, receipt):
                raise CommandRefused("ACQUIRED_IN_FUTURE")
            _check_identity(org_id, cleaned)
            condition = conditions.chosen_condition(org_id, condition_id)
            row = PropertyAsset.objects.create(
                id=asset_id,
                organization_id=org_id,
                item=item,
                variant=variant,
                home_location=home,
                location=place,
                place_kind="STORAGE" if place is not None else "UNKNOWN",
                acquisition_cost=cost,
                condition=condition,
                **cleaned,
            )
            record_event(receipt, current, row, "CREATED")

        return _plan(asset_id, apply, {"asset_created": True})

    request = {
        "item_id": item_id,
        "variant_id": variant_id,
        "home_location_id": home_location_id,
        "location_id": location_id,
        "values": {key: None if value is None else str(value) for key, value in values.items()}
        if isinstance(values, dict)
        else values,
        "acquisition_cost": None if acquisition_cost is None else str(acquisition_cost),
    }
    # Only when given, so a retry of an operation from before PROP-12 still replays.
    if condition_id is not None:
        request["condition_id"] = str(condition_id)
    return _run(context, "PROPERTY_ASSET_CREATE", request, build)


def add_to_inventory(
    *, asset_id, revision, item_id, home_location_id, variant_id=None, condition_id=None, **context
):
    """Associate an equipment-only shared asset with Inventory without moving it (EQA-5)."""
    canonical_id(asset_id)
    canonical_id(item_id)
    canonical_id(home_location_id)
    _optional_id(variant_id)
    _optional_id(condition_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        home = _home(org_id, home_location_id)
        _require(actor, "property", home.pk)
        row = PropertyAsset.objects.filter(organization_id=org_id, pk=asset_id).first()
        if row is None:
            raise CommandRefused("ASSET_NOT_FOUND")
        if row.item_id is not None or row.home_location_id is not None:
            raise CommandRefused("ALREADY_IN_INVENTORY")

        def apply(receipt, current):
            _lock(org_id)
            locked_home = _home(org_id, home_location_id)
            row = (
                PropertyAsset.objects.select_for_update()
                .filter(organization_id=org_id, pk=asset_id)
                .first()
            )
            if row is None:
                raise CommandRefused("ASSET_NOT_FOUND")
            _require(current, "property", locked_home.pk)
            _stale(row, expected)
            if row.item_id is not None or row.home_location_id is not None:
                raise CommandRefused("ALREADY_IN_INVENTORY")
            _open(row)
            item = CatalogItem.objects.filter(organization_id=org_id, pk=item_id).first()
            if item is None:
                raise CommandRefused("ITEM_NOT_FOUND")
            if item.kind != "INVENTORY" or item.tracking_mode != "INDIVIDUAL":
                raise CommandRefused("ITEM_NOT_INDIVIDUAL")
            if not item.active:
                raise CommandRefused("ITEM_INACTIVE")
            variant = None
            if variant_id is not None:
                variant = CatalogVariant.objects.filter(
                    organization_id=org_id, item=item, pk=variant_id
                ).first()
                if variant is None:
                    raise CommandRefused("VARIANT_NOT_FOUND")
                if not variant.active:
                    raise CommandRefused("VARIANT_INACTIVE")
            elif item.variants.exists():
                raise CommandRefused("VARIANT_REQUIRED")
            condition = conditions.chosen_condition(org_id, condition_id)
            row.item = item
            row.variant = variant
            row.home_location = locked_home
            row.condition = condition
            _save(
                receipt,
                current,
                row,
                ["item", "variant", "home_location", "condition"],
                "ADDED_TO_INVENTORY",
            )

        return _plan(
            asset_id,
            apply,
            {"added_to_inventory": True},
            {
                "item_id": str(item_id),
                "variant_id": None if variant_id is None else str(variant_id),
                "home_location_id": str(home_location_id),
                "condition_id": None if condition_id is None else str(condition_id),
            },
        )

    request = {
        "asset_id": str(asset_id),
        "revision": revision,
        "item_id": str(item_id),
        "variant_id": None if variant_id is None else str(variant_id),
        "home_location_id": str(home_location_id),
        "condition_id": None if condition_id is None else str(condition_id),
    }
    return _run(context, "PROPERTY_ASSET_ADD_TO_INVENTORY", request, build)


def _change(
    context, command_type, asset_id, revision, request, check, change, flags, response=None
):
    """One change to an existing asset: ``check(actor, row)`` authorizes it before the lock,
    and ``change(receipt, actor, row)`` makes it under the lock. ``response`` adds to the
    receipt's response, which the database reads (``cya_property_asset_evt_bi``)."""
    canonical_id(asset_id)
    org_id = context["organization_id"]

    def build(actor):
        expected = _revision(revision)
        check(actor, _asset(org_id, asset_id))

        def apply(receipt, current):
            _lock(org_id)
            row = _asset(org_id, asset_id, lock=True)
            # The lock is taken after authorization; authorize again on the locked row.
            check(current, row)
            _stale(row, expected)
            change(receipt, current, row)

        return _plan(asset_id, apply, flags, response)

    return _run(
        context, command_type, {"asset_id": asset_id, "revision": revision, **request}, build
    )


def update_asset(*, asset_id, revision, values, **context):
    """Change the asset id, serial number, make, model, barcode or acquisition date."""
    org_id = context["organization_id"]
    cleaned = None

    def check(actor, row):
        nonlocal cleaned
        cleaned = _values(values)
        _require(actor, "property", row.home_location_id)

    def change(receipt, actor, row):
        _open(row)
        changed = [
            field
            for field, value in cleaned.items()
            if (field not in {"name", "category"} or value is not None)
            and getattr(row, field) != value
        ]
        if not changed:
            raise CommandRefused("NO_CHANGE")
        if cleaned["acquired_on"] and cleaned["acquired_on"] > _today(actor, receipt):
            raise CommandRefused("ACQUIRED_IN_FUTURE")
        _check_identity(org_id, cleaned, exclude=row.pk)
        for field in changed:
            setattr(row, field, cleaned[field])
        _save(receipt, actor, row, changed, "UPDATED")

    request = {
        "values": {key: None if value is None else str(value) for key, value in values.items()}
        if isinstance(values, dict)
        else values
    }
    return _change(
        context,
        "PROPERTY_ASSET_UPDATE",
        asset_id,
        revision,
        request,
        check,
        change,
        {"asset_updated": True},
    )


def _typed_place(org_id, *, place_kind, location_id=None, vehicle_id=None, place_name=None):
    """Validate one EQA-3 place without loading a module's private model."""
    if place_kind == "STORAGE":
        if location_id is None or vehicle_id is not None or place_name is not None:
            raise CommandRefused("INVALID_PLACE")
        place = _place(org_id, location_id)
        if place is None:
            raise CommandRefused("INVALID_PLACE")
        return {
            "place_kind": "STORAGE",
            "location_id": place.pk,
            "place_vehicle_id": None,
            "place_name": None,
        }
    if place_kind == "VEHICLE":
        if vehicle_id is None or location_id is not None or place_name is not None:
            raise CommandRefused("INVALID_PLACE")
        from cya.vehicle_checks.facade import vehicle_contexts

        found = vehicle_contexts(org_id, [vehicle_id]).get(str(vehicle_id))
        if found is None:
            raise CommandRefused("VEHICLE_NOT_FOUND")
        if not found.active:
            raise CommandRefused("VEHICLE_INACTIVE")
        return {
            "place_kind": "VEHICLE",
            "location_id": None,
            "place_vehicle_id": found.pk,
            "place_name": None,
        }
    if place_kind == "NAMED":
        if location_id is not None or vehicle_id is not None:
            raise CommandRefused("INVALID_PLACE")
        name = _text("place", place_name, 200, True)
        return {
            "place_kind": "NAMED",
            "location_id": None,
            "place_vehicle_id": None,
            "place_name": name,
        }
    if place_kind == "UNKNOWN":
        if any(value is not None for value in (location_id, vehicle_id, place_name)):
            raise CommandRefused("INVALID_PLACE")
        return {
            "place_kind": "UNKNOWN",
            "location_id": None,
            "place_vehicle_id": None,
            "place_name": None,
        }
    raise CommandRefused("INVALID_PLACE")


def move_asset(
    *,
    asset_id,
    revision,
    location_id=None,
    place_kind=None,
    vehicle_id=None,
    place_name=None,
    note="",
    condition_id=None,
    **context,
):
    """Record one typed place transition in the asset's existing history (EQA-3, PROP-2).

    ``location_id`` alone remains the Inventory storage-place form for existing callers.
    """
    _optional_id(location_id)
    _optional_id(vehicle_id)
    typed_request = place_kind is not None
    if place_kind is None:
        place_kind = "STORAGE" if location_id is not None else "UNKNOWN"
    if place_kind != "NAMED" and place_name is not None:
        raise CommandRefused("INVALID_PLACE")
    note = _reason(note, required=False)
    org_id = context["organization_id"]

    def check(actor, row):
        _require(actor, "property", row.home_location_id)

    def change(receipt, actor, row):
        _open(row)
        place = _typed_place(
            org_id,
            place_kind=place_kind,
            location_id=location_id,
            vehicle_id=vehicle_id,
            place_name=place_name,
        )
        if all(getattr(row, key) == value for key, value in place.items()):
            raise CommandRefused("NO_CHANGE")
        condition = conditions.chosen_condition(org_id, condition_id)
        row.location_id = place["location_id"]
        row.place_kind = place["place_kind"]
        row.place_vehicle_id = place["place_vehicle_id"]
        row.place_name = place["place_name"]
        _save(
            receipt,
            actor,
            row,
            ["location", "place_kind", "place_vehicle_id", "place_name"],
            "MOVED",
            note,
        )
        record_condition(receipt, actor, row, condition)

    request = {"location_id": location_id}
    if typed_request:
        request = {
            "place_kind": place_kind,
            "location_id": location_id,
            "vehicle_id": vehicle_id,
            "place_name": place_name,
            "note": note,
        }
    elif note:
        request["note"] = note
    if condition_id is not None:
        request["condition_id"] = str(condition_id)
    return _change(
        context,
        "PROPERTY_ASSET_MOVE",
        asset_id,
        revision,
        request,
        check,
        change,
        {"asset_moved": True},
    )


def record_condition(receipt, actor, row, condition):
    """Set the asset's condition value as part of ``receipt``'s command (PROP-12): a
    CONDITION_CHANGED event, or nothing when ``condition`` is None or already the asset's. The
    caller has checked the command's own permission, the revision and that the asset is open."""
    if condition is None or row.condition_id == condition.pk:
        return False
    row.condition = condition
    _save(receipt, actor, row, ["condition"], "CONDITION_CHANGED")
    return True


def set_condition(*, asset_id, revision, condition_id, **context):
    """Record the asset's condition: one of the agency's active values (PROP-12)."""
    org_id = context["organization_id"]

    def check(actor, row):
        if condition_id is None:
            raise CommandRefused("INVALID_CONDITION")
        _require(actor, "property", row.home_location_id)

    def change(receipt, actor, row):
        _open(row)
        if not record_condition(
            receipt, actor, row, conditions.chosen_condition(org_id, condition_id)
        ):
            raise CommandRefused("NO_CHANGE")

    return _change(
        context,
        "PROPERTY_ASSET_CONDITION",
        asset_id,
        revision,
        {"condition_id": condition_id},
        check,
        change,
        {"condition_recorded": True},
    )


def _person_change(field, command_type, event_type):
    def command(*, asset_id, revision, recipient_id, **context):
        _optional_id(recipient_id)
        org_id = context["organization_id"]

        def check(actor, row):
            _require(actor, "property", row.home_location_id)

        def change(receipt, actor, row):
            _open(row)
            person = _recipient(org_id, recipient_id)
            if getattr(row, f"{field}_id") == (person.pk if person else None):
                raise CommandRefused("NO_CHANGE")
            if field == "custodian" and person is None and row.status == "PERMANENTLY_ISSUED":
                raise CommandRefused("CUSTODIAN_REQUIRED")
            setattr(row, field, person)
            _save(receipt, actor, row, [field], event_type)

        return _change(
            context,
            command_type,
            asset_id,
            revision,
            {"recipient_id": recipient_id},
            check,
            change,
            {f"{field}_changed": True},
        )

    return command


set_custodian = _person_change("custodian", "PROPERTY_ASSET_CUSTODY", "CUSTODY_CHANGED")
set_custodian.__doc__ = "Record who has the asset, or no one (PROP-2)."
set_responsible = _person_change(
    "responsible", "PROPERTY_ASSET_RESPONSIBILITY", "RESPONSIBILITY_CHANGED"
)
set_responsible.__doc__ = "Record who is accountable for the asset, or no one (PROP-2)."


def rehome_asset(*, asset_id, revision, home_location_id, **context):
    """Change the storage location the asset belongs to; needs property at both (IAZ-2, STO-2)."""
    canonical_id(home_location_id)
    org_id = context["organization_id"]

    def check(actor, row):
        _location_exists(org_id, home_location_id, "HOME_LOCATION_INVALID")
        _require(actor, "property", row.home_location_id, home_location_id)
        # CST-3: the home decides who sees and changes the cost, so a re-home may not give the
        # actor financial access to this asset that they lack at its current home.
        access = Access(actor.user)
        for permission in ("financial_view", "financial_manage"):
            if access.allows(permission, home_location_id) and not access.allows(
                permission, row.home_location_id
            ):
                raise CommandRefused("REHOME_WOULD_SHOW_COST")

    def change(receipt, actor, row):
        home = _home(org_id, home_location_id)
        if row.home_location_id == home.pk:
            raise CommandRefused("NO_CHANGE")
        row.home_location = home
        _save(receipt, actor, row, ["home_location"], "REHOMED")

    return _change(
        context,
        "PROPERTY_ASSET_REHOME",
        asset_id,
        revision,
        {"home_location_id": home_location_id},
        check,
        change,
        {"asset_rehomed": True},
    )


def would_contain_itself(org_id, asset_id, parent_id):
    """Whether attaching ``asset_id`` to ``parent_id`` makes the asset part of itself (PROP-3)."""
    current, steps = str(parent_id), 0
    while current is not None:
        if current == str(asset_id):
            return True
        steps += 1
        if steps > MAX_CHAIN:
            return True
        parent = (
            PropertyAsset.objects.filter(
                organization_id=org_id,
                pk=current,
                item__isnull=False,
                home_location__isnull=False,
            )
            .values_list("parent_id", flat=True)
            .first()
        )
        current = str(parent) if parent else None
    return False


def attach_asset(*, asset_id, revision, parent_id, **context):
    """Attach the asset to another asset, or detach it (``parent_id`` None) (PROP-3)."""
    _optional_id(parent_id)
    org_id = context["organization_id"]

    def check(actor, row):
        homes = [row.home_location_id]
        if parent_id is not None:
            homes.append(_asset(org_id, parent_id).home_location_id)
        _require(actor, "property", *homes)

    def change(receipt, actor, row):
        _open(row)
        parent = None
        if parent_id is not None:
            parent = _asset(org_id, parent_id, lock=True)
            if parent.status in CLOSED_STATUSES:
                raise CommandRefused("PARENT_CLOSED")
            # PROP-3 across attachments and open assignments to an asset (#613): the new parent
            # may not hold this asset through any mix of the two.
            from cya.inventory.assignment import would_be_part_of_itself

            if would_contain_itself(org_id, row.pk, parent.pk) or would_be_part_of_itself(
                org_id, row.pk, parent.pk
            ):
                raise CommandRefused("ASSET_CYCLE")
        if row.parent_id == (parent.pk if parent else None):
            raise CommandRefused("NO_CHANGE")
        row.parent = parent
        _save(receipt, actor, row, ["parent"], "ATTACHED" if parent else "DETACHED")

    return _change(
        context,
        "PROPERTY_ASSET_ATTACH",
        asset_id,
        revision,
        {"parent_id": parent_id},
        check,
        change,
        {"attached": parent_id is not None},
        # The receipt names the parent, so the database binds the event to it (PROP-3).
        {"parent_id": parent_id},
    )


def set_status(*, asset_id, revision, status, reason="", **context):
    """Put the asset in or out of service (PROP-2).

    A permanent issue is an assignment (PROP-6, #613): it is made, returned and converted back
    with the assignment commands (``cya.inventory.assignment``), which record and restore the
    asset's previous status, so this command neither sets nor clears PERMANENTLY_ISSUED."""

    def check(actor, row):
        if status not in SETTABLE_STATUSES:
            # Retiring and writing off are decisions on property incidents (PROP-12, #617).
            raise CommandRefused("STATUS_NOT_AVAILABLE")
        if status == "PERMANENTLY_ISSUED":
            raise CommandRefused("PERMANENT_ISSUE_VIA_ASSIGNMENT")
        _reason(reason, required=False)
        _require(actor, "property", row.home_location_id)

    def change(receipt, actor, row):
        _open(row)
        if row.status == "PERMANENTLY_ISSUED":
            raise CommandRefused("PERMANENT_ISSUE_VIA_ASSIGNMENT")
        if row.status == status:
            raise CommandRefused("NO_CHANGE")
        text = _reason(reason, required=False)
        row.status = status
        _save(receipt, actor, row, ["status"], "STATUS_CHANGED", text)

    return _change(
        context,
        "PROPERTY_ASSET_STATUS",
        asset_id,
        revision,
        {"status": status, "reason": reason},
        check,
        change,
        {"status": status if status in SETTABLE_STATUSES else None},
    )


def correct_cost(*, asset_id, revision, acquisition_cost, reason, **context):
    """Correct the acquisition cost, or record it as unknown; needs financial manage at the home
    location and a reason (CST-3, LCR-1)."""

    def check(actor, row):
        parse_cost(acquisition_cost)
        _reason(reason, required=True)
        _require(actor, "property", row.home_location_id)
        _require(actor, "financial_manage", row.home_location_id)

    def change(receipt, actor, row):
        cost = parse_cost(acquisition_cost)
        if row.acquisition_cost == cost:
            raise CommandRefused("NO_CHANGE")
        row.acquisition_cost = cost
        _save(
            receipt,
            actor,
            row,
            ["acquisition_cost"],
            "COST_CORRECTED",
            _reason(reason, required=True),
        )

    return _change(
        context,
        "PROPERTY_ASSET_COST_CORRECT",
        asset_id,
        revision,
        {
            "acquisition_cost": None if acquisition_cost is None else str(acquisition_cost),
            "reason": reason,
        },
        check,
        change,
        # The audit snapshot never carries the cost (CST-3).
        {"cost_corrected": True},
    )


# Reading --------------------------------------------------------------------------------------


def visible_assets(user, access=None):
    """The assets whose home location grants ``user`` property (IAZ-2, IAZ-5)."""
    access = access or Access(user)
    homes = access.locations("property")
    return PropertyAsset.objects.filter(
        organization_id=user.organization_id, home_location_id__in=homes
    )


def named_places(rows, limit):
    """The place names in use by ``rows``, the assets whose places the user may see (EQA-3)."""
    names = rows.filter(place_kind="NAMED").exclude(place_name="")
    return list(
        names.order_by("place_name").values_list("place_name", flat=True).distinct()[:limit]
    )


def may_view_cost(access, asset):
    """CST-3: financial view at the asset's home location."""
    return access.allows("financial_view", asset.home_location_id)


@dataclass
class Outstanding:
    """Outstanding assets (INVM-3, CST-5): their count and, where the user has financial view,
    their value. The value is complete only when no counted asset has an unknown cost (CST-4)."""

    count: int = 0
    valued_count: int = 0
    known: Decimal = Decimal("0")
    known_count: int = 0
    unknown_count: int = 0

    @property
    def complete(self):
        return self.unknown_count == 0

    @property
    def rounded(self):
        return self.known.quantize(CENT)


def outstanding(user, access=None):
    """Count and value the outstanding assets ``user`` may see; permanently issued, retired and
    written-off assets are not outstanding (CST-5)."""
    access = access or Access(user)
    total = Outstanding()
    rows = visible_assets(user, access).filter(status__in=PROPERTY_OUTSTANDING_STATUSES)
    for home_id, cost in rows.values_list("home_location_id", "acquisition_cost"):
        total.count += 1
        if not access.allows("financial_view", home_id):
            continue
        total.valued_count += 1
        if cost is None:
            total.unknown_count += 1
        else:
            total.known += cost
            total.known_count += 1
    return total


def has_assets(*, item_id=None, variant_id=None):
    """Whether any asset is of this item or variant (PROP-1: its tracking mode is then fixed)."""
    rows = PropertyAsset.objects.all()
    if item_id is not None:
        rows = rows.filter(item_id=item_id)
    if variant_id is not None:
        rows = rows.filter(variant_id=variant_id)
    return rows.exists()


def location_has_property(organization_id, location_id):
    """Whether a location is the home of an asset, or holds one physically (STO-2)."""
    rows = PropertyAsset.objects.filter(organization_id=organization_id)
    return (
        rows.filter(home_location_id=location_id).exists()
        or rows.filter(location_id=location_id).exclude(status__in=CLOSED_STATUSES).exists()
    )

