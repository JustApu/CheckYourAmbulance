"""Packaging units and their fixed conversions (SPEC 10.6 CAT-6, CAT-7, issue #581).

Every quantity is held in the item's base unit. An item or one of its variants may have packaging
units, each a fixed number of base units (synthetic: *box = 100 each*) and optionally with its
own barcode (CAT-9). A variant uses its own packaging units and, for a unit name it does not
define, its item's (CAT-2). A conversion is never edited: it is retired and a new one added,
which applies only to later transactions (CAT-7). Retiring a unit also retires its barcodes, so a
scan never resolves to a retired conversion. The base unit cannot change while the item has an
active packaging unit, because each conversion is counted in it; the database repeats that rule.

``entered_quantity`` is the record a transaction line keeps (LED-2): the quantity, unit and
conversion as entered, and the quantity in base units. The ledger (issue #584) stores it, so a
later retirement or replacement never changes a posted line.

Writes need the agency-wide ``catalog`` grant (IAZ-2) and run under the agency and item locks,
like every catalog command; each appends a CatalogEvent with the complete post-change record.
"""

import re
import unicodedata

from django.db.models import Q

from cya.accounts.fields import new_id
from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import catalog
from cya.inventory.models import MAX_BASE_QUANTITY, CatalogBarcode, UnitConversion

WHOLE = re.compile(r"^[0-9]{1,7}$")
# The largest quantity one line may enter. With at most MAX_BASE_QUANTITY base units in a packaging
# unit, a base quantity is at most 10**12, well inside the signed 64-bit integer the ledger
# (issue #584) stores it in.
MAX_ENTERED_QUANTITY = 1000000


def unit_key(name):
    """The matching key for a unit name: whitespace collapsed, NFC-normalized and case-folded."""
    return unicodedata.normalize("NFC", " ".join(name.split())).casefold()


def whole_number(value):
    """A form value as an int when it is plain digits; otherwise the value, for the command to
    refuse."""
    text = str(value or "").strip()
    return int(text) if WHOLE.match(text) else value


def conversion_snapshot(row):
    return {
        "unit": row.unit,
        "base_quantity": row.base_quantity,
        "base_unit": row.base_unit,
        "variant_id": str(row.variant_id) if row.variant_id else None,
        "state": row.state,
    }


def available_units(item, variant=None, *, overlay=None):
    """The active packaging units a quantity of this item or variant may be entered in (CAT-6).

    A variant's own unit replaces an item unit of the same name (CAT-2). The base unit, with a
    conversion of one, is always available as well and is not listed here. Sorted by size. A
    read-only ``overlay`` contributes records an outer command plans to create or change.
    """
    variant_id = str(variant.pk) if variant is not None else None
    overlaid = {}
    if overlay is not None:
        overlaid = {str(row.pk): row for row in overlay.units_for(str(item.pk), variant_id)}
    rows = UnitConversion.objects.filter(item_id=item.pk, state="ACTIVE")
    if variant is None:
        rows = rows.filter(variant__isnull=True)
    else:
        rows = rows.filter(Q(variant__isnull=True) | Q(variant_id=variant_id))
    available = [row for row in rows.select_related("variant") if str(row.pk) not in overlaid]
    available.extend(row for row in overlaid.values() if row.state == "ACTIVE")
    chosen = {}
    for row in available:
        if row.variant_id is not None or row.unit_key not in chosen:
            chosen[row.unit_key] = row
    return sorted(chosen.values(), key=lambda row: (row.base_quantity, row.unit_key, str(row.pk)))


def entered_quantity(*, item, quantity, variant=None, unit_conversion_id=None, overlay=None):
    """The quantity, unit and conversion as entered, and the base quantity (LED-2, CAT-7).

    ``unit_conversion_id`` None means the base unit. A retired unit, or one the item or variant
    does not use, is refused. The result is what a posted line keeps; nothing reads the
    conversion again later.
    """
    if (
        isinstance(quantity, bool)
        or not isinstance(quantity, int)
        or not 1 <= quantity <= MAX_ENTERED_QUANTITY
    ):
        raise CommandRefused("INVALID_QUANTITY")
    if variant is not None and variant.item_id != item.pk:
        raise CommandRefused("CATALOG_VARIANT_NOT_FOUND")
    if unit_conversion_id is None:
        return {
            "quantity": quantity,
            "unit": item.base_unit,
            "unit_conversion_id": None,
            "base_per_unit": 1,
            "base_quantity": quantity,
        }
    canonical_id(unit_conversion_id)
    for row in available_units(item, variant, overlay=overlay):
        if str(row.pk) == unit_conversion_id:
            return {
                "quantity": quantity,
                "unit": row.unit,
                "unit_conversion_id": str(row.pk),
                "base_per_unit": row.base_quantity,
                "base_quantity": quantity * row.base_quantity,
            }
    raise CommandRefused("UNIT_NOT_AVAILABLE")


def _base_quantity(value):
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_BASE_QUANTITY:
        raise CommandRefused("INVALID_CONVERSION")
    return value


def add_unit(*, item_id, unit, base_quantity, variant_id=None, **context):
    """Add a packaging unit of ``base_quantity`` base units to an item or one of its variants."""
    canonical_id(item_id)
    if variant_id is not None:
        canonical_id(variant_id)
    org_id = context["organization_id"]
    unit_conversion_id = new_id()

    def build(actor):
        catalog._require_catalog(actor, context)
        name = catalog._line(unit, limit=catalog.MAX_UNIT, reason="INVALID_UNIT")
        quantity = _base_quantity(base_quantity)
        key = unit_key(name)

        def apply(receipt, current):
            catalog._lock_agency(org_id)
            item = catalog._locked_item(org_id, item_id)
            variant = None
            if variant_id is not None:
                variant = catalog._locked_variant(org_id, item.pk, variant_id)
            if key == unit_key(item.base_unit):
                raise CommandRefused("UNIT_IS_BASE_UNIT")
            variant_key = str(variant.pk) if variant else ""
            if UnitConversion.objects.filter(
                item=item, variant_key=variant_key, active_unit_key=key
            ).exists():
                raise CommandRefused("UNIT_EXISTS")
            if (
                variant is not None
                and CatalogBarcode.objects.filter(
                    variant=variant,
                    state="ACTIVE",
                    unit_conversion__variant__isnull=True,
                    unit_conversion__unit_key=key,
                ).exists()
            ):
                # The variant's active barcodes name the item's unit of this name: replacing it
                # would leave them naming a unit the variant no longer uses (CAT-2, CAT-9).
                raise CommandRefused("UNIT_REPLACES_BARCODED_UNIT")
            row = UnitConversion.objects.create(
                id=unit_conversion_id,
                organization_id=org_id,
                item=item,
                variant=variant,
                variant_key=variant_key,
                unit=name,
                unit_key=key,
                active_unit_key=key,
                base_quantity=quantity,
                base_unit=item.base_unit,
            )
            catalog._write_event(
                receipt,
                current,
                item,
                "UNIT_ADDED",
                conversion_snapshot(row),
                variant=variant,
                unit_conversion=row,
            )

        return catalog._plan(
            item_id, apply, {"unit_added": True}, unit_conversion_id=unit_conversion_id
        )

    return catalog._run(
        context,
        "CATALOG_UNIT_ADD",
        {
            "item_id": item_id,
            "variant_id": variant_id,
            "unit": unit,
            "base_quantity": base_quantity,
        },
        build,
    )


def retire_unit(*, item_id, unit_conversion_id, **context):
    """Retire a packaging unit and its barcodes; later transactions cannot use it (CAT-7)."""
    canonical_id(item_id)
    canonical_id(unit_conversion_id)
    org_id = context["organization_id"]

    def build(actor):
        catalog._require_catalog(actor, context)

        def apply(receipt, current):
            catalog._lock_agency(org_id)
            item = catalog._locked_item(org_id, item_id)
            row = (
                UnitConversion.objects.select_for_update()
                .filter(organization_id=org_id, item=item, pk=unit_conversion_id)
                .first()
            )
            if row is None:
                raise CommandRefused("UNIT_NOT_FOUND")
            if row.state != "ACTIVE":
                raise CommandRefused("NO_CHANGE")
            barcodes = list(
                CatalogBarcode.objects.select_for_update()
                .filter(organization_id=org_id, unit_conversion=row, state="ACTIVE")
                .order_by("code", "id")
            )
            for barcode in barcodes:
                barcode.state = "RETIRED"
                barcode.active_code = None
                barcode.save(update_fields=["state", "active_code"])
                catalog._write_event(
                    receipt,
                    current,
                    item,
                    "BARCODE_RETIRED",
                    catalog.barcode_snapshot(barcode),
                    variant=barcode.variant,
                    barcode=barcode,
                )
            row.state = "RETIRED"
            row.active_unit_key = None
            row.save(update_fields=["state", "active_unit_key"])
            catalog._write_event(
                receipt,
                current,
                item,
                "UNIT_RETIRED",
                conversion_snapshot(row),
                variant=row.variant,
                unit_conversion=row,
            )

        return catalog._plan(
            item_id, apply, {"unit_retired": True}, unit_conversion_id=unit_conversion_id
        )

    return catalog._run(
        context,
        "CATALOG_UNIT_RETIRE",
        {"item_id": item_id, "unit_conversion_id": unit_conversion_id},
        build,
    )
