"""Starting a transaction from the stock page (issue #796).

A link from the stock page names what the user was looking at: ``target`` (an item, or
``item/variant``), ``source`` (a location) and ``group`` (one stock group). The page it opens
fills in its form from them and saves nothing. Each value is checked against what the user may
see, and one that does not hold is left out, so a stale or edited link gives an empty field and
never another item. The forms and commands then check everything again, as for any other entry.

When the user started from one stock group, the form offers to take the line from exactly that
group. Clearing the box, or changing the line's item or location, takes the usual suggestion
instead (MOV-2).
"""

from dataclasses import dataclass

from cya.authorization.backend import canonical_id
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.inventory import stock, units
from cya.inventory.models import CatalogItem, CatalogVariant, StockBalance


@dataclass(frozen=True)
class StockContext:
    item_id: str = ""
    variant_id: str = ""
    location_id: str = ""
    group_id: str = ""
    lot: str = ""
    expiry: str = ""  # an ISO date, or empty

    @property
    def target(self):
        """The value of an item choice: ``item`` or ``item/variant``."""
        return self.item_id + (f"/{self.variant_id}" if self.variant_id else "")

    def group_fields(self):
        """What a form row carries to take its line from the chosen group."""
        return {
            "group": self.group_id,
            "group_for": group_for(self.target, self.location_id) if self.group_id else "",
        }


def _id(value):
    try:
        return str(canonical_id(value)) if value else ""
    except (TypeError, ValueError):
        return ""


def from_query(user, query):
    """The context named by ``query``, as far as it is valid for ``user``."""
    org_id = user.organization_id
    item_text, _slash, variant_text = query.get("target", "").partition("/")
    item_id, variant_id = _id(item_text), _id(variant_text)
    if not item_id or (variant_text and not variant_id):
        return StockContext(location_id=_location(user, query))
    items = CatalogItem.objects.filter(organization_id=org_id, pk=item_id)
    variants = CatalogVariant.objects.filter(
        organization_id=org_id, item_id=item_id, pk=variant_id or None
    )
    if not items.exists() or (variant_id and not variants.exists()):
        return StockContext(location_id=_location(user, query))
    location_id = _location(user, query)
    group_id, found = _id(query.get("group")), None
    if group_id and location_id:
        found = StockBalance.objects.filter(
            organization_id=org_id,
            pk=group_id,
            item_id=item_id,
            variant_id=variant_id or None,
            location_id=location_id,
            quantity__gt=0,
        ).first()
    if found is None:
        return StockContext(item_id=item_id, variant_id=variant_id, location_id=location_id)
    return StockContext(
        item_id=item_id,
        variant_id=variant_id,
        location_id=location_id,
        group_id=str(found.pk),
        lot=found.lot,
        expiry=found.expiry.isoformat() if found.expiry else "",
    )


def _location(user, query):
    """The location named, if the user may see stock there (IAZ-5)."""
    wanted = _id(query.get("source"))
    seen = {str(pk) for pk in stock.viewable_location_ids(user)} if wanted else ()
    return wanted if wanted in seen else ""


# Taking a line from the chosen group ----------------------------------------------------------


def group_for(target, location_id):
    return f"{target}|{location_id}"


def posted_group(post, prefix):
    return {
        "group": post.get(prefix + "group", ""),
        "group_for": post.get(prefix + "group_for", ""),
    }


def chosen_picks(user, line, row, location_id):
    """The whole line from the group the user chose, or None to take the suggestion.

    Only the quantity is worked out here. The command refuses a group that no longer has enough,
    is not usable for this, or is not the user's to take.
    """
    target = str(line["item_id"] or "") + (f"/{line['variant_id']}" if line["variant_id"] else "")
    if not row.get("group") or row.get("group_for") != group_for(target, location_id):
        return None
    base = base_quantity(user, line)
    return None if base is None else [{"balance_id": row["group"], "quantity": base}]


def base_quantity(user, line):
    """The line's quantity in base units, or None when the command will refuse the line."""
    try:
        item = CatalogItem.objects.filter(
            organization_id=user.organization_id, pk=canonical_id(line["item_id"])
        ).first()
        variant = None
        if line["variant_id"]:
            variant = CatalogVariant.objects.filter(
                organization_id=user.organization_id, pk=canonical_id(line["variant_id"])
            ).first()
        if item is None or (line["variant_id"] and variant is None):
            return None
        unit = line["unit_conversion_id"]
        return units.entered_quantity(
            item=item,
            variant=variant,
            quantity=line["quantity"],
            unit_conversion_id=canonical_id(unit) if unit else None,
        )["base_quantity"]
    except (CommandRefused, CommandDenied, TypeError, ValueError):
        return None


def describe_groups(user, rows):
    """Give each row still offering a chosen group its ``group_label``; drop one the user may not
    see or that is gone."""
    wanted = {_id(row.get("group")) for row in rows} - {""}
    if not wanted:
        return rows
    seen = {
        str(found.pk): found
        for found in StockBalance.objects.filter(
            organization_id=user.organization_id,
            pk__in=wanted,
            quantity__gt=0,
            location_id__in=stock.viewable_location_ids(user),
        ).select_related("item", "location")
    }
    for row in rows:
        found = seen.get(_id(row.get("group")))
        if found is None:
            row["group"] = ""
            continue
        row["group_label"] = (
            f"{f'lot {found.lot}' if found.lot else 'no lot'}, "
            f"{f'expires {found.expiry.isoformat()}' if found.expiry else 'no expiration date'}, "
            f"{found.quantity} {found.item.base_unit} at {found.location.name}"
        )
    return rows
