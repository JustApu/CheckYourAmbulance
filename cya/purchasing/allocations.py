"""What a purchase is for, and how its amount is shared out (SPEC 20.0.0 PAL-1 to PAL-3, PAL-5).

A request or an order has one default allocation and each line may have its own (issues #627 and
#629 store them). This module checks what was entered, keeps it, and does the arithmetic. Nothing
here is an account and nothing is posted to one.

Amounts are exact: shares are worked out on fractions and rounded half up to the cent, and the
last part takes the difference, so the parts always add up to the line.
"""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from decimal import Decimal
from fractions import Fraction

from cya.accounts.fields import new_id
from cya.purchasing import references
from cya.purchasing.commands import PurchasingRefused, evidence
from cya.purchasing.lists import current_values, one_line, record_id
from cya.purchasing.models import (
    AMOUNT,
    BASES,
    CATEGORY,
    COST_CENTER,
    LOCATION,
    MAX_AMOUNT_DIGITS,
    MAX_NAME,
    MAX_PARTS,
    MAX_PATH,
    PERCENT,
    PROJECT,
    PurchaseAllocation,
    PurchaseAllocationPart,
)

CENT = Decimal("0.01")
WHOLE = Decimal(100)
LIMIT = Decimal(10) ** (MAX_AMOUNT_DIGITS - 2)
# The part's field for each of the agency's lists.
LIST_FIELDS = {
    "category": CATEGORY,
    "cost_center": COST_CENTER,
    "project": PROJECT,
    "location": LOCATION,
}
RECORD_FIELDS = references.KINDS
FIELDS = (*LIST_FIELDS, *RECORD_FIELDS)


@dataclass(frozen=True)
class Part:
    """One part: its share, a percentage or an amount, and what it is for.

    A person chooses list values and other modules' records by id, and may name a vehicle, an
    asset or a storage location in text instead. ``clean`` fills in the names of what was chosen.
    """

    share: Decimal
    category_id: str | None = None
    cost_center_id: str | None = None
    project_id: str | None = None
    location_id: str | None = None
    vehicle_id: str | None = None
    asset_id: str | None = None
    storage_location_id: str | None = None
    category_name: str = ""
    cost_center_name: str = ""
    project_name: str = ""
    location_name: str = ""
    vehicle_name: str = ""
    asset_name: str = ""
    storage_location_name: str = ""

    def chosen(self, field):
        return getattr(self, f"{field}_id")

    def named(self, field):
        return getattr(self, f"{field}_name")


@dataclass(frozen=True)
class Allocation:
    basis: str
    total: Decimal
    parts: tuple[Part, ...]


def _money(value, field, *, code="INVALID_ALLOCATION"):
    """A whole number of cents within the limits of a stored amount."""
    if not isinstance(value, Decimal) or not value.is_finite() or abs(value) >= LIMIT:
        raise PurchasingRefused(code, field)
    exact = value.quantize(CENT)
    if exact != value:
        raise PurchasingRefused(code, field)
    return exact


def _shares(basis, parts, line_total, default):
    """The shares as stored and what they add up to (PAL-2)."""
    if basis not in BASES:
        raise PurchasingRefused("INVALID_ALLOCATION", "basis")
    shares = [_money(part.share, "share") for part in parts]
    if any(share <= 0 for share in shares):
        raise PurchasingRefused("INVALID_ALLOCATION", "share")
    if basis == PERCENT:
        total = WHOLE.quantize(CENT)
    elif default:
        # Amounts must add up to one line, and a default is used by any number of them.
        raise PurchasingRefused("DEFAULT_BY_PERCENT", "basis")
    elif line_total is None:
        raise PurchasingRefused("AMOUNT_NEEDS_TOTAL", "basis")
    else:
        total = _money(line_total, "line_total")
    if sum(shares) != total:
        raise PurchasingRefused("PARTS_DO_NOT_ADD_UP", "share")
    return shares, total


def _kept_names(kept):
    """{(field, id): name} of everything the earlier allocations named by id."""
    return {
        (field, part.chosen(field)): part.named(field)
        for allocation in kept
        for part in allocation.parts
        for field in FIELDS
        if part.chosen(field) is not None
    }


def _name_values(parts, organization_id, kept):
    """{(field, id): name} of the list values chosen, or a refusal (PAL-3)."""
    values, names = current_values(organization_id), {}
    for field, kind in LIST_FIELDS.items():
        for value_id in {part.chosen(field) for part in parts} - {None}:
            record_id(value_id, field)
            value = values.get(value_id)
            if value is None or value.kind != kind:
                raise PurchasingRefused("VALUE_NOT_FOUND", field)
            if value.active:
                names[field, value_id] = value.path
            elif (field, value_id) in kept:
                names[field, value_id] = kept[field, value_id]
            else:
                raise PurchasingRefused("VALUE_RETIRED", field)
    return names


def _name_records(parts, user, kept):
    """{(field, id): name} of the vehicles, assets and storage locations chosen, or a refusal."""
    names = {}
    for field in RECORD_FIELDS:
        ids = {part.chosen(field) for part in parts} - {None}
        for chosen in ids:
            record_id(chosen, field)
        found = references.find(user, field, ids)
        for chosen in ids:
            if chosen in found:
                names[field, chosen] = found[chosen][:MAX_PATH]
            elif (field, chosen) in kept:
                names[field, chosen] = kept[field, chosen]
            else:
                raise PurchasingRefused("RECORD_NOT_FOUND", field)
    return names


def clean(user, basis, parts, *, line_total=None, default=False, kept: Iterable[Allocation] = ()):
    """The allocation as it is stored, or ``PurchasingRefused`` naming the first field at fault.

    Call it in a command's ``prepare``: ``commands.run`` holds the agency's row there, so the
    lists cannot change before the command commits. ``line_total`` is the line's amount, or None
    while it is unknown. ``default`` is a request's or an order's own allocation. ``kept`` are the
    allocations of the record's earlier revision: what they name may stay although it was retired
    or its module is gone, with the name it had, but it cannot be chosen anew (PAL-3).
    """
    if not isinstance(parts, (list, tuple)) or not all(isinstance(part, Part) for part in parts):
        raise PurchasingRefused("INVALID_ALLOCATION")
    if not 1 <= len(parts) <= MAX_PARTS:
        raise PurchasingRefused("PART_COUNT")
    shares, total = _shares(basis, parts, line_total, default)
    kept = _kept_names(kept)
    names = {
        **_name_values(parts, str(user.organization_id), kept),
        **_name_records(parts, user, kept),
    }
    cleaned, seen = [], set()
    for part, share in zip(parts, shares, strict=True):
        said = {}
        for field in FIELDS:
            chosen = part.chosen(field)
            if chosen is not None:
                said[f"{field}_name"] = names[field, chosen]
            elif field in RECORD_FIELDS:
                said[f"{field}_name"] = one_line(part.named(field), field, MAX_NAME)
            else:
                said[f"{field}_name"] = ""
        part = replace(part, share=share, **said)
        purpose = tuple(part.chosen(field) or part.named(field).casefold() for field in FIELDS)
        if purpose in seen:
            raise PurchasingRefused("DUPLICATE_PART")
        seen.add(purpose)
        cleaned.append(part)
    return Allocation(basis, total, tuple(cleaned))


def for_line(default, own):
    """The allocation of a line: its own, else the document's default; None is for nothing named.

    A line that is for nothing although its document has a default has an allocation of its own,
    with one part that names nothing.
    """
    return own if own is not None else default


# Arithmetic


def _cents(value):
    return int(value.scaleb(2))


def share_out(total, weights):
    """``total`` in parts proportional to ``weights``, to the cent; the last takes the difference.

    Each part is rounded half up. No part passes what is left of the total, so many parts of a
    few cents never make the last one negative.
    """
    total = _money(total, "total")
    weights = [Fraction(weight) for weight in weights]
    if not weights or any(weight < 0 for weight in weights) or not sum(weights):
        raise ValueError("shares need weights that are not negative and not all zero")
    whole, sign = abs(_cents(total)), -1 if total < 0 else 1
    left, parts = whole, []
    for weight in weights[:-1]:
        exact = whole * weight / sum(weights)
        part = min(left, int(exact + Fraction(1, 2)))
        parts.append(part)
        left -= part
    return tuple(sign * Decimal(part).scaleb(-2) for part in (*parts, left))


def part_amounts(allocation, line_total):
    """What each part of a line comes to; None for each while the line's amount is unknown."""
    if line_total is None:
        return (None,) * len(allocation.parts)
    if allocation.basis == AMOUNT and line_total != allocation.total:
        raise PurchasingRefused("PARTS_DO_NOT_ADD_UP", "share")
    return share_out(line_total, [part.share for part in allocation.parts])


def share_charge(charge, lines):
    """A document's shipping, tax or discount, shared among its lines (PAL-2).

    ``lines`` are (amount or None, quantity) pairs. The charge follows the lines' amounts, or
    their quantities while any amount is unknown or when every line is free.
    """
    amounts = [amount for amount, _quantity in lines]
    if any(amount is None for amount in amounts) or not sum(amounts):
        return share_out(charge, [quantity for _amount, quantity in lines])
    return share_out(charge, amounts)


def part_charges(allocation, charge):
    """A line's share of a charge among its parts, as the line itself is split."""
    return share_out(charge, [part.share for part in allocation.parts])


# Storage


def store(allocation, receipt, actor):
    """Write a cleaned allocation in the command that uses it; its id.

    The parts come first, one at a time and in order. The allocation completes them: the database
    refuses it unless every part is there and they add up.
    """
    allocation_id = str(new_id())
    for ordinal, part in enumerate(allocation.parts, start=1):
        PurchaseAllocationPart.objects.create(
            organization_id=receipt.organization_id,
            allocation_id=allocation_id,
            ordinal=ordinal,
            **vars(part),
        )
    PurchaseAllocation.objects.create(
        id=allocation_id,
        basis=allocation.basis,
        total=allocation.total,
        part_count=len(allocation.parts),
        **evidence(receipt, actor),
    )
    return allocation_id


def load(organization_id, allocation_ids):
    """{id: Allocation} as they were written, with the names they had then.

    The names are not filtered by reader: a page shows a line only to those who may see it
    (PAZ-5) and another module's record only as PLK-3 allows.
    """
    rows = PurchaseAllocation.objects.filter(
        organization_id=organization_id, pk__in=list(allocation_ids)
    ).prefetch_related("parts")
    names = Part.__dataclass_fields__
    return {
        str(row.pk): Allocation(
            row.basis,
            row.total,
            tuple(
                Part(**{name: getattr(part, name) for name in names})
                for part in sorted(row.parts.all(), key=lambda part: part.ordinal)
            ),
        )
        for row in rows
    }
