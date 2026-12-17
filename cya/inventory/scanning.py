"""Barcode and QR scanning and printed labels (SPEC 10.6 CAT-9, VW-4; issue #583).

Scanning is optional everywhere and always has a manual alternative (CAT-9). A scan reaches
the server as a string, the same from a camera, a keyboard-emulating scanner or typing, and
:func:`resolve` says what it identifies:

- **a label code** this module issued: ``CYA`` and eight base32 characters, such as
  ``CYA7K2M9QXP``. A label names one item, variant, packaging unit, storage location or stock
  group (item or variant, location, lot and expiry). The code is short so that a Code 128
  label fits a shelf edge; it carries only an opaque identifier, never a credential (VW-4);
- **a GS1 barcode** (GS1-128, GS1 DataMatrix or GS1 QR): the GTIN is looked up among the
  catalog's barcodes, and the lot (AI 10) and expiration (AI 17) are read where present;
- **any other code assigned in the catalog** (an EAN, UPC, Code 128 or QR value), matched
  exactly; a valid GTIN also matches its equivalent 8-, 12-, 13- and 14-digit forms.

An unknown code is reported, never guessed (CAT-9): no partial or fuzzy match is made, and a
code that matches two records is refused as ambiguous. A record the user may not see is absent
(IAZ-5), so it reads as unknown. A label stays readable after its record is retired or made
inactive, and the result says so.

Labels are issued by an audited command (``SCAN_LABEL_ISSUE``), once per target. A code is
never reassigned, so a printed label always names the same record. Issuing needs catalog
access for a catalog label, manage storage at the location for a location label, and view stock
at the location for a stock-group label.
"""

import base64
import calendar
import datetime
import hashlib
import re
import secrets
import unicodedata
from dataclasses import dataclass

from django.utils import timezone

from cya.accounts.fields import new_id
from cya.accounts.models import Organization
from cya.authorization.backend import canonical_id
from cya.authorization.persistence import current_custom_role_ids, digest
from cya.core.audit_commands import CommandDenied, CommandRefused, Plan, run_command
from cya.inventory.access import (
    current_entries,
    current_role_ids,
    granting_permissions,
    location_path,
    resolve_access,
)
from cya.inventory.catalog import effective_settings
from cya.inventory.commands import authorizer
from cya.inventory.models import (
    CatalogBarcode,
    CatalogItem,
    CatalogVariant,
    PropertyAsset,
    ScanLabel,
    StorageLocation,
    UnitConversion,
)

LABEL_CODE = re.compile(r"^CYA[A-Z2-7]{8}$")
MAX_SCAN = 512
MAX_LOT = 100
# The location-scoped permissions with which a user handles a location's stock or storage.
LOCATION_USE = ("view_stock", "withdraw", "manage_stock", "adjust", "manage_storage")
# Permissions with which a user sees which item a code names, besides catalog access.
ITEM_USE = ("view_stock", "withdraw", "manage_stock", "adjust")
CATALOG_KINDS = ("ITEM", "VARIANT", "PACKAGING")
SCAN_KINDS = (*CATALOG_KINDS, "LOCATION", "STOCK_GROUP")
GS = "\x1d"
# Symbology identifiers a scanner may prefix (ISO/IEC 15424) that announce GS1 data.
GS1_PREFIXES = ("]C1", "]e0", "]d2", "]Q3", "]J1")


class ScanError(Exception):
    """A scan that could not be read; ``reason_code`` says why."""

    def __init__(self, reason_code):
        super().__init__(reason_code)
        self.reason_code = reason_code


# GS1 ----------------------------------------------------------------------------------------

# Application identifiers read here: fixed length (data characters) or variable up to a limit.
# Only GTIN, lot and expiry are used; the others are recognized so a code carrying them parses.
GS1_FIXED = {
    "00": 18,
    "01": 14,
    "02": 14,
    "11": 6,
    "12": 6,
    "13": 6,
    "15": 6,
    "16": 6,
    "17": 6,
    "20": 2,
}
GS1_VARIABLE = {
    "10": 20,
    "21": 20,
    "22": 20,
    "30": 8,
    "37": 8,
    "240": 30,
    "241": 30,
    "250": 30,
    "400": 30,
    "90": 30,
    "91": 90,
    "92": 90,
    "93": 90,
    "94": 90,
    "95": 90,
    "96": 90,
    "97": 90,
    "98": 90,
    "99": 90,
}
# AIs 3100 to 3699 (measures): a four-digit AI and six digits.
MEASURE_AI = re.compile(r"^3[1-6]\d\d$")
DIGITS = re.compile(r"^\d+$")


def gtin_valid(value):
    """Whether ``value`` is an 8-, 12-, 13- or 14-digit GTIN with a correct check digit."""
    if not isinstance(value, str) or len(value) not in (8, 12, 13, 14) or not DIGITS.match(value):
        return False
    body, check = value[:-1], int(value[-1])
    total = sum(int(digit) * (3 if index % 2 == 0 else 1) for index, digit in enumerate(body[::-1]))
    return (10 - total % 10) % 10 == check


def gtin_forms(value):
    """The equivalent forms of a valid GTIN, longest first (GTIN-14 and its shorter encodings)."""
    gtin = value.zfill(14)
    forms = [gtin]
    if gtin.startswith("0"):
        forms.append(gtin[1:])
    if gtin.startswith("00"):
        forms.append(gtin[2:])
    if gtin.startswith("000000"):
        forms.append(gtin[6:])
    return forms


def _gs1_date(value, today):
    """A GS1 YYMMDD date; day 00 means the month's last day, and the century follows GS1's
    sliding window (General Specifications 7.12)."""
    if not DIGITS.match(value):
        raise ScanError("INVALID_GS1")
    two_digit, month, day = int(value[:2]), int(value[2:4]), int(value[4:])
    year = today.year - today.year % 100 + two_digit
    if two_digit - today.year % 100 >= 51:
        year -= 100
    elif two_digit - today.year % 100 <= -50:
        year += 100
    if not 1 <= month <= 12:
        raise ScanError("INVALID_GS1")
    last = calendar.monthrange(year, month)[1]
    if day == 0:
        day = last
    if not 1 <= day <= last:
        raise ScanError("INVALID_GS1")
    return datetime.date(year, month, day)


def _element_string(data):
    """Split a GS1 element string (fields separated by GS) into (AI, value) pairs."""
    fields = []
    position = 0
    while position < len(data):
        if data[position] == GS:
            position += 1
            continue
        for size in (2, 3, 4):
            ai = data[position : position + size]
            if ai in GS1_FIXED or ai in GS1_VARIABLE or (size == 4 and MEASURE_AI.match(ai)):
                break
        else:
            raise ScanError("INVALID_GS1")
        position += len(ai)
        if ai in GS1_FIXED or MEASURE_AI.match(ai):
            length = GS1_FIXED.get(ai, 6)
            value = data[position : position + length]
            if len(value) != length or GS in value:
                raise ScanError("INVALID_GS1")
            position += length
        else:
            end = data.find(GS, position)
            end = len(data) if end < 0 else end
            value = data[position:end]
            if not value or len(value) > GS1_VARIABLE[ai]:
                raise ScanError("INVALID_GS1")
            position = end
        fields.append((ai, value))
    return fields


def _bracketed(data):
    """Split the human-readable form, such as ``(01)09506000134352(17)271231(10)AB12``."""
    fields = re.findall(r"\((\d{2,4})\)([^()]*)", data)
    if not fields or "".join(f"({ai}){value}" for ai, value in fields) != data:
        raise ScanError("INVALID_GS1")
    return [(ai, value) for ai, value in fields]


@dataclass(frozen=True)
class Gs1Data:
    gtin: str | None
    lot: str
    expiry: datetime.date | None
    # True when data after a variable-length field could not be read reliably (see resolve).
    incomplete: bool = False


def parse_gs1(raw, *, today=None):
    """Read GTIN, lot and expiry from GS1 data, or return None when ``raw`` is not GS1.

    GS1 data is recognized by a GS1 symbology identifier, a GS character or the bracketed
    human-readable form. Malformed GS1 data raises ``INVALID_GS1``; nothing is guessed.
    """
    today = today or timezone.now().date()
    data = raw
    for prefix in GS1_PREFIXES:
        if data.startswith(prefix):
            data = data[len(prefix) :]
            break
    else:
        if data.startswith("("):
            fields = _bracketed(data)
            return _gs1_values(fields, today)
        if GS not in data:
            return None
    return _gs1_values(_element_string(data), today)


def _gs1_values(fields, today):
    seen = {}
    for ai, value in fields:
        if ai in seen and seen[ai] != value:
            raise ScanError("INVALID_GS1")
        seen[ai] = value
        if ai in GS1_FIXED or MEASURE_AI.match(ai):
            if len(value) != GS1_FIXED.get(ai, 6) or not DIGITS.match(value):
                raise ScanError("INVALID_GS1")
        elif ai in GS1_VARIABLE:
            if not value or len(value) > GS1_VARIABLE[ai]:
                raise ScanError("INVALID_GS1")
        else:
            raise ScanError("INVALID_GS1")
    gtin = seen.get("01")
    if gtin is not None and not gtin_valid(gtin):
        raise ScanError("INVALID_GS1")
    expiry = _gs1_date(seen["17"], today) if "17" in seen else None
    return Gs1Data(gtin=gtin, lot=seen.get("10", ""), expiry=expiry)


# Access -------------------------------------------------------------------------------------


class Viewer:
    """One user's Inventory access, loaded once per scan (IAZ-4, IAZ-5)."""

    def __init__(self, user):
        self.organization_id = user.organization_id
        self.roles = current_role_ids(user)
        self.entries = current_entries(organization_id=user.organization_id, role_ids=self.roles)
        self._parents = None

    def path(self, location_id):
        """Target-to-root ids, from the agency's locations loaded once (as access.location_path)."""
        if location_id is None:
            return (None,)
        if self._parents is None:
            self._parents = {
                str(row["id"]): str(row["parent_id"]) if row["parent_id"] else None
                for row in StorageLocation.objects.filter(
                    organization_id=self.organization_id
                ).values("id", "parent_id")
            }
        path, current = [], str(location_id)
        while current is not None:
            if current in path or current not in self._parents:
                raise ValueError("location is not in this organization")
            path.append(current)
            current = self._parents[current]
        return (*path, None)

    def allowed(self, permission, location_id=None):
        try:
            path = self.path(location_id)
        except ValueError:
            return False
        return resolve_access(
            role_ids=self.roles, permission=permission, location_path=path, entries=self.entries
        ).allowed

    def anywhere(self, permissions):
        """Whether any of ``permissions`` is allowed at the root or at a location an entry names.

        A manage-stock allow names a place where view stock may be allowed (IAZ-4, #686).
        """
        granting = granting_permissions(permissions)
        places = {None} | {
            entry.location_id
            for entry in self.entries
            if entry.permission in granting and entry.effect == "ALLOW"
        }
        return any(
            self.allowed(permission, place) for permission in permissions for place in places
        )

    @property
    def catalog(self):
        return self.allowed("catalog")

    def sees_items(self):
        """Which item a code names is shown with catalog access or any stock permission."""
        return self.catalog or self.anywhere(ITEM_USE)

    def may_scan(self):
        return self.sees_items() or self.anywhere(LOCATION_USE)

    def sees_location(self, location_id):
        return any(self.allowed(permission, location_id) for permission in LOCATION_USE)


# Resolution ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class ScanResult:
    """What a scanned code identifies. ``kind`` is ITEM, VARIANT, PACKAGING, LOCATION or
    STOCK_GROUP; ``source`` is LABEL, GS1 or BARCODE."""

    kind: str
    source: str
    code: str
    item: CatalogItem | None = None
    variant: CatalogVariant | None = None
    unit_conversion: UnitConversion | None = None
    location: StorageLocation | None = None
    lot: str = ""
    expiry: datetime.date | None = None
    gtin: str | None = None
    # GS1 data whose lot (and anything after it) was not read: enter it by hand.
    incomplete: bool = False


def _clean(raw):
    if not isinstance(raw, str):
        raise ScanError("INVALID_CODE")
    value = raw.strip(" \t\r\n")
    if not value or len(value) > MAX_SCAN:
        raise ScanError("INVALID_CODE")
    if any(unicodedata.category(character) == "Cc" and character != GS for character in value):
        raise ScanError("INVALID_CODE")
    return value


def _catalog_kind(barcode):
    if barcode.unit_conversion_id is not None:
        return "PACKAGING"
    return "VARIANT" if barcode.variant_id is not None else "ITEM"


def _barcode(viewer, codes, *, source, code, gs1=None):
    """The single record the catalog assigns one of ``codes`` to; None if none does."""
    # A user who may not see catalog items learns nothing about catalog codes, not even that
    # one is ambiguous (IAZ-5).
    if not viewer.sees_items():
        return None
    rows = list(
        CatalogBarcode.objects.filter(
            organization_id=viewer.organization_id, active_code__in=codes
        ).select_related("item", "variant", "unit_conversion")
    )
    targets = {(row.item_id, row.variant_id, row.unit_conversion_id) for row in rows}
    if len(targets) > 1:
        raise ScanError("AMBIGUOUS_CODE")
    if not rows:
        return None
    row = rows[0]
    return ScanResult(
        kind=_catalog_kind(row),
        source=source,
        code=code,
        item=row.item,
        variant=row.variant,
        unit_conversion=row.unit_conversion,
        lot=gs1.lot if gs1 else "",
        expiry=gs1.expiry if gs1 else None,
        gtin=gs1.gtin if gs1 else None,
        incomplete=bool(gs1 and gs1.incomplete),
    )


def _label(viewer, code):
    row = (
        ScanLabel.objects.filter(organization_id=viewer.organization_id, code=code)
        .select_related("item", "variant", "unit_conversion", "location")
        .first()
    )
    if row is None:
        return None
    if row.kind in CATALOG_KINDS and not viewer.sees_items():
        return None
    if row.location_id is not None and not viewer.sees_location(row.location_id):
        return None
    if row.kind == "STOCK_GROUP" and not viewer.sees_items():
        return None
    return ScanResult(
        kind=row.kind,
        source="LABEL",
        code=code,
        item=row.item,
        variant=row.variant,
        unit_conversion=row.unit_conversion,
        location=row.location,
        lot=row.lot,
        expiry=row.expiry,
    )


def resolve(user, raw, *, today=None):
    """What ``raw`` identifies for this user, or None when nothing they may see has that code.

    Raises ScanError: INVALID_CODE (empty, too long or control characters), INVALID_GS1
    (malformed GS1 data) or AMBIGUOUS_CODE (the code names two records).
    """
    value = _clean(raw)
    viewer = Viewer(user)
    upper = value.upper()
    if LABEL_CODE.match(upper):
        return _label(viewer, upper)
    gs1 = parse_gs1(value, today=today)
    if gs1 is not None:
        if gs1.gtin is None:
            return None
        return _barcode(viewer, gtin_forms(gs1.gtin), source="GS1", code=value, gs1=gs1)
    # A valid GTIN is looked up in all its equivalent forms at once (the code itself is one), so
    # two records holding equivalent forms are refused as ambiguous, never chosen between.
    if gtin_valid(value):
        return _barcode(viewer, gtin_forms(value), source="BARCODE", code=value)
    found = _barcode(viewer, [value], source="BARCODE", code=value)
    if found is not None:
        return found
    # A keyboard scanner may drop the GS1 symbology identifier and separators; a code that
    # starts with AI 01 and a valid GTIN is then read as GS1. Without separators the end of a
    # variable-length field (such as the lot, AI 10) is unknown, so it and everything after it
    # are not read: the result says so and the lot is entered by hand. Fixed-length fields
    # before it (such as the expiry, AI 17) are read. Nothing is guessed.
    if value.startswith("01") and len(value) > 16 and gtin_valid(value[2:16]):
        gs1 = _undelimited(value, today or timezone.now().date())
        if gs1 is None:
            return None
        return _barcode(viewer, gtin_forms(gs1.gtin), source="GS1", code=value, gs1=gs1)
    return None


def _undelimited(value, today):
    """GTIN and the fixed-length fields before any variable-length one, or None if unreadable."""
    fixed = []
    position = 0
    while position < len(value):
        ai = value[position : position + 2]
        if ai not in GS1_FIXED:
            break
        length = GS1_FIXED[ai]
        field = value[position + 2 : position + 2 + length]
        if len(field) != length:
            return None
        fixed.append((ai, field))
        position += 2 + length
    try:
        data = _gs1_values(fixed, today)
    except ScanError:
        return None
    rest = value[position:]
    return Gs1Data(gtin=data.gtin, lot="", expiry=data.expiry, incomplete=bool(rest))


def reserved(code):
    """Whether a catalog code would read as a label code (CAT-9: never two records)."""
    return bool(LABEL_CODE.match(code.upper()))


def code_forms(code):
    """``code`` and, for a valid GTIN, its equivalent forms: what a scan of it matches."""
    return gtin_forms(code) if gtin_valid(code) else [code]


def catalog_assigns(organization_id, code):
    """Whether an active catalog barcode uses ``code`` or an equivalent form of it."""
    return CatalogBarcode.objects.filter(
        organization_id=organization_id, active_code__in=code_forms(code)
    ).exists()


def assigned_elsewhere(organization_id, code):
    """Whether an active catalog barcode, or an asset's barcode (PROP-2, issue #611), already
    uses ``code`` or, for a GTIN, an equivalent form of it."""
    return catalog_assigns(organization_id, code) or (
        PropertyAsset.objects.filter(
            organization_id=organization_id, barcode__in=code_forms(code)
        ).exists()
    )


# Labels -------------------------------------------------------------------------------------


def target_key(
    kind,
    *,
    item_id=None,
    variant_id=None,
    unit_conversion_id=None,
    location_id=None,
    lot="",
    expiry=None,
):
    """SHA-256 of a label target's identity; the database recomputes it (one label a target)."""
    parts = [
        kind,
        str(item_id or ""),
        str(variant_id or ""),
        str(unit_conversion_id or ""),
        str(location_id or ""),
        expiry.isoformat() if expiry else "",
        lot,
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def new_code():
    """A random label code: CYA and eight base32 characters (40 random bits)."""
    return "CYA" + base64.b32encode(secrets.token_bytes(5)).decode()


def existing_label(organization_id, kind, **target):
    return ScanLabel.objects.filter(
        organization_id=organization_id, target_key=target_key(kind, **target)
    ).first()


def clean_lot(value):
    if value is None:
        return ""
    if not isinstance(value, str):
        raise CommandRefused("INVALID_LOT")
    value = unicodedata.normalize("NFC", value.strip())
    if len(value) > MAX_LOT or any(unicodedata.category(c).startswith("C") for c in value):
        raise CommandRefused("INVALID_LOT")
    return value


def clean_expiry(value):
    if value in (None, ""):
        return None
    if isinstance(value, datetime.date):
        return value
    try:
        return datetime.date.fromisoformat(value)
    except (TypeError, ValueError):
        raise CommandRefused("INVALID_EXPIRY") from None


def _require(actor, context, permission, location_id=None):
    org_id = context["organization_id"]
    roles = current_role_ids(actor.user)
    entries = current_entries(organization_id=org_id, role_ids=roles)
    try:
        path = location_path(location_id, organization_id=org_id)
    except ValueError:
        raise CommandRefused("LOCATION_NOT_FOUND") from None
    if not resolve_access(
        role_ids=roles, permission=permission, location_path=path, entries=entries
    ).allowed:
        raise CommandDenied(actor)


def _catalog_target(org_id, kind, item_id, variant_id, unit_conversion_id):
    item = CatalogItem.objects.filter(organization_id=org_id, pk=item_id).first()
    if item is None:
        raise CommandRefused("CATALOG_ITEM_NOT_FOUND")
    variant = None
    if variant_id is not None:
        variant = CatalogVariant.objects.filter(
            organization_id=org_id, item=item, pk=variant_id
        ).first()
        if variant is None:
            raise CommandRefused("CATALOG_VARIANT_NOT_FOUND")
    unit = None
    if unit_conversion_id is not None:
        unit = UnitConversion.objects.filter(
            organization_id=org_id, item=item, pk=unit_conversion_id
        ).first()
        if unit is None or (unit.variant_id is not None and unit.variant_id != variant_id):
            raise CommandRefused("UNIT_NOT_FOUND")
    shape = {"ITEM": (False, False), "VARIANT": (True, False)}
    if kind == "PACKAGING":
        if unit is None:
            raise CommandRefused("INVALID_LABEL")
    elif shape[kind] != (variant is not None, unit is not None):
        raise CommandRefused("INVALID_LABEL")
    return item, variant, unit


def _stock_target(org_id, item_id, variant_id, lot, expiry):
    item, variant, _unit = _catalog_target(org_id, "ITEM", item_id, None, None)
    if variant_id is not None:
        variant = CatalogVariant.objects.filter(
            organization_id=org_id, item=item, pk=variant_id
        ).first()
        if variant is None:
            raise CommandRefused("CATALOG_VARIANT_NOT_FOUND")
    if item.kind != "INVENTORY":
        raise CommandRefused("ITEM_NOT_STOCKED")
    if item.tracking_mode == "INDIVIDUAL":
        raise CommandRefused("ITEM_IS_ASSET")
    if variant is None and item.variants.exists():
        raise CommandRefused("VARIANT_REQUIRED")
    settings = effective_settings(item, variant)
    if lot and settings["lot_policy"] == "NOT_TRACKED":
        raise CommandRefused("LOT_NOT_TRACKED")
    if expiry and settings["expiry_policy"] == "NOT_TRACKED":
        raise CommandRefused("EXPIRY_NOT_TRACKED")
    # A stock group of a required lot or expiry always has one (LOT-1).
    if not lot and settings["lot_policy"] == "REQUIRED":
        raise CommandRefused("LOT_REQUIRED")
    if not expiry and settings["expiry_policy"] == "REQUIRED":
        raise CommandRefused("EXPIRY_REQUIRED")
    return item, variant


def issue_label(
    *,
    kind,
    item_id=None,
    variant_id=None,
    unit_conversion_id=None,
    location_id=None,
    lot=None,
    expiry=None,
    **context,
):
    """Issue the label code for one target (CAT-9); refused with LABEL_EXISTS if it has one."""
    for value in (item_id, variant_id, unit_conversion_id, location_id):
        if value is not None:
            canonical_id(value)
    org_id = context["organization_id"]
    label_id = new_id()
    code = new_code()

    def build(actor):
        if kind not in SCAN_KINDS:
            raise CommandRefused("INVALID_LABEL")
        lot_value = clean_lot(lot) if kind == "STOCK_GROUP" else ""
        expiry_value = clean_expiry(expiry) if kind == "STOCK_GROUP" else None
        if kind != "STOCK_GROUP" and (lot not in (None, "") or expiry not in (None, "")):
            raise CommandRefused("INVALID_LABEL")
        if kind in CATALOG_KINDS:
            if location_id is not None or item_id is None:
                raise CommandRefused("INVALID_LABEL")
            _require(actor, context, "catalog")
        elif kind == "LOCATION":
            if location_id is None or any((item_id, variant_id, unit_conversion_id)):
                raise CommandRefused("INVALID_LABEL")
            _require(actor, context, "manage_storage", location_id)
        else:
            if location_id is None or item_id is None or unit_conversion_id is not None:
                raise CommandRefused("INVALID_LABEL")
            _require(actor, context, "view_stock", location_id)
        target = {
            "item_id": item_id,
            "variant_id": variant_id,
            "unit_conversion_id": unit_conversion_id,
            "location_id": location_id,
            "lot": lot_value,
            "expiry": expiry_value,
        }

        def apply(receipt, current):
            Organization.objects.select_for_update().get(pk=org_id)
            item = variant = unit = location = None
            if kind in CATALOG_KINDS:
                item, variant, unit = _catalog_target(
                    org_id, kind, item_id, variant_id, unit_conversion_id
                )
            if kind in ("LOCATION", "STOCK_GROUP"):
                location = StorageLocation.objects.filter(
                    organization_id=org_id, pk=location_id
                ).first()
                if location is None:
                    raise CommandRefused("LOCATION_NOT_FOUND")
            if kind == "STOCK_GROUP":
                item, variant = _stock_target(org_id, item_id, variant_id, lot_value, expiry_value)
            key = target_key(kind, **target)
            if ScanLabel.objects.filter(organization_id=org_id, target_key=key).exists():
                raise CommandRefused("LABEL_EXISTS")
            if (
                ScanLabel.objects.filter(organization_id=org_id, code=code).exists()
                or CatalogBarcode.objects.filter(organization_id=org_id, code=code).exists()
            ):
                raise CommandRefused("LABEL_CODE_COLLISION")
            ScanLabel.objects.create(
                id=label_id,
                organization_id=org_id,
                code=code,
                kind=kind,
                item=item,
                variant=variant,
                unit_conversion=unit,
                location=location,
                lot=lot_value,
                expiry=expiry_value,
                target_key=key,
                command=receipt,
                actor_user=current.user,
                actor_roles_at_time=list(current.roles),
                actor_custom_roles_at_time=sorted(current_custom_role_ids(current.user)),
                recorded_at=receipt.recorded_at,
            )

        return Plan(
            response_body={"label_id": label_id, "code": code},
            apply=apply,
            target_type="SCAN_LABEL",
            target_id=label_id,
            new_snapshot={"schema_version": 1, "values": {"kind": kind, "code": code}},
        )

    request = {
        "kind": kind,
        "item_id": item_id,
        "variant_id": variant_id,
        "unit_conversion_id": unit_conversion_id,
        "location_id": location_id,
        "lot": lot,
        "expiry": expiry.isoformat() if isinstance(expiry, datetime.date) else expiry,
    }
    canonical_id(context["actor_id"])
    return run_command(
        organization_id=org_id,
        operation_id=context["operation_id"],
        command_type="SCAN_LABEL_ISSUE",
        request_digest=digest(request),
        correlation_id=context["correlation_id"],
        request_attempt_id=context["request_attempt_id"],
        authorize=authorizer(org_id, context["actor_id"]),
        prepare=build,
    )


# Code 128 -----------------------------------------------------------------------------------

# Bar and space widths of Code 128 symbols 0 to 106 (ISO/IEC 15417, table 1); 106 is STOP,
# drawn with its final two-module bar.
CODE128 = (
    "212222 222122 222221 121223 121322 131222 122213 122312 132212 221213 "
    "221312 231212 112232 122132 122231 113222 123122 123221 223211 221132 "
    "221231 213212 223112 312131 311222 321122 321221 312212 322112 322211 "
    "212123 212321 232121 111323 131123 131321 112313 132113 132311 211313 "
    "231113 231311 112133 112331 132131 113123 113321 133121 313121 211331 "
    "231131 213113 213311 213131 311123 311321 331121 312113 312311 332111 "
    "314111 221411 431111 111224 111422 121124 121421 141122 141221 112214 "
    "112412 122114 122411 142112 142211 241211 221114 413111 241112 134111 "
    "111242 121142 121241 114212 124112 124211 411212 421112 421211 212141 "
    "214121 412121 111143 111341 131141 114113 114311 411113 411311 113141 "
    "114131 311141 411131 211412 211214 211232 2331112"
).split()
START_B = 104
STOP = 106
QUIET = 10


def code128_symbols(text):
    """Code 128 symbol values for ``text`` in code set B, with START B, check and STOP."""
    if not text or any(not 32 <= ord(character) <= 126 for character in text):
        raise ValueError("Code 128 set B encodes printable ASCII only")
    values = [ord(character) - 32 for character in text]
    check = (START_B + sum(position * value for position, value in enumerate(values, 1))) % 103
    return [START_B, *values, check, STOP]


def code128_modules(text):
    """The barcode as module widths, alternating bar and space, starting with a bar."""
    return [int(width) for value in code128_symbols(text) for width in CODE128[value]]


def code128_svg(text, *, module=2, height=60):
    """An SVG Code 128 barcode with quiet zones; the readable text is printed by the page."""
    widths = code128_modules(text)
    x = QUIET * module
    bars = []
    for index, width in enumerate(widths):
        if index % 2 == 0:
            bars.append(f'<rect x="{x}" y="0" width="{width * module}" height="{height}"/>')
        x += width * module
    total = x + QUIET * module
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {height}" '
        f'width="{total}" height="{height}" role="img" aria-label="Barcode {text}" '
        f'shape-rendering="crispEdges"><rect width="{total}" height="{height}" fill="#fff"/>'
        f'<g fill="#000">{"".join(bars)}</g></svg>'
    )
