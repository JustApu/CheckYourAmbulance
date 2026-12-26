"""Disposition pages and reason settings (SPEC 10.8 MOV-3, MOV-11, IAZ-1, IAZ-5; issue #594).

The list shows the drafts a user may edit and the posted or discarded dispositions with a line at
a location where they may view stock. A disposition the user may not see is not found (IAZ-5).
Every change goes through ``cya.inventory.dispositions`` or ``disposition_reasons``, which check
the grants again. Reason settings need *inventory settings* at the agency root.
"""

import logging
import uuid

from django.db import DatabaseError, transaction
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.models import User
from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.inventory import (
    allocation,
    backdating_entry,
    disposition_reasons,
    dispositions,
    ledger,
    stock,
    stock_context,
    units,
)
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.item_labels import (
    ItemChoice,
    choice_options,
    preserve_ambiguous_draft_choices,
)
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    InventoryDisposition,
    InventoryDispositionEvent,
    InventoryDispositionLine,
    InventoryDispositionReason,
    InventoryDispositionReasonEvent,
    StockBalance,
    StorageLocation,
    Supplier,
    UnitConversion,
)
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
STATUS_LABELS = {"DRAFT": "Draft", "POSTED": "Posted", "DISCARDED": "Discarded"}
EVENT_LABELS = {
    "CREATED": "Created",
    "UPDATED": "Saved",
    "DISCARDED": "Discarded",
    "POSTED": "Posted",
}
FILTERS = {"drafts": "DRAFT", "posted": "POSTED", "discarded": "DISCARDED"}
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
REFUSALS = {
    **backdating_entry.REFUSALS,
    "DISPOSITION_NOT_FOUND": "That disposition was not found.",
    "DISPOSITION_NOT_DRAFT": "This disposition is no longer a draft.",
    "DISPOSITION_HAS_NO_LINES": "Add at least one line before posting.",
    "STALE_REVISION": "Someone changed this disposition. Review the latest details and try again.",
    "INVALID_DISPOSITION": "The disposition details were not valid.",
    "DISPOSITION_REASON_REQUIRED": "Choose a reason.",
    "DISPOSITION_REASON_NOT_FOUND": "That reason was not found.",
    "DISPOSITION_REASON_INACTIVE": "That reason is inactive. Choose an active reason.",
    "SUPPLIER_REQUIRED": "Choose the supplier this stock is returned to.",
    "SUPPLIER_NOT_ALLOWED": "Only a supplier-return reason names a supplier.",
    "SUPPLIER_NOT_FOUND": "That supplier was not found.",
    "SUPPLIER_INACTIVE": "That supplier is inactive. Choose an active supplier.",
    "INVALID_NOTES": "Enter notes of up to 2,000 characters.",
    "INVALID_LINES": "A disposition has at most 50 lines.",
    "INVALID_LINE": "A line was not valid. Choose an item and a location on every line you fill.",
    "INVALID_QUANTITY": "Enter each quantity as a whole number greater than zero.",
    "INVALID_PICKS": "A line's stock groups were not valid. Reload the page and try again.",
    "ITEM_NOT_FOUND": "Choose an item on every line you fill.",
    "VARIANT_NOT_FOUND": "A variant was not found for its item.",
    "UNIT_NOT_FOUND": "A unit was not found.",
    "CATALOG_ITEM_NOT_FOUND": "An item was not found in the catalog.",
    "CATALOG_VARIANT_NOT_FOUND": "A variant was not found for its item.",
    "VARIANT_REQUIRED": "Choose a variant for an item that has variants.",
    "ITEM_NOT_STOCKED": "Only inventory items are disposed of as stock.",
    "ITEM_IS_ASSET": "Individually tracked property is not disposed of as stock.",
    "UNIT_NOT_AVAILABLE": "A unit is not available for its item.",
    "LOCATION_NOT_FOUND": "A location was not found.",
    "LOCATION_RETIRED": "A location is retired.",
    "LOCATION_NOT_POSTABLE": "Stock cannot be disposed of from an in-transit location.",
    "LOCATION_QUARANTINED": "Stock in quarantine is disposed of only from quarantine.",
    "STOCK_GROUP_NOT_FOUND": "A stock group is no longer at that location. Choose another group.",
    "DUPLICATE_STOCK_GROUP": "A stock group is named twice. Combine its quantities.",
    "INSUFFICIENT_STOCK": (
        "A stock group holds less than the quantity chosen from it, now or, for a backdated "
        "posting, at some time since."
    ),
    "SELECTION_EXCEEDS_REQUEST": "A line's groups add up to more than the quantity.",
    "SELECTION_REQUIRED": "Choose the stock groups to dispose of.",
    "SELECTION_SHORT": "A line's groups must add up to the whole quantity; there is no overdraw.",
    "STOCK_EXPIRED": "Expired stock can be disposed of.",
    "STOCK_HELD": "Held stock can be disposed of with adjust.",
    "STOCK_NOT_USABLE": "That stock group cannot be disposed of.",
    "TOO_MANY_STOCK_GROUPS": "There are too many stock groups at that location to choose from.",
}
REASON_REFUSALS = {
    "INVALID_DISPOSITION_REASON": "The reason details were not valid.",
    "INVALID_DISPOSITION_REASON_NAME": "Enter a reason name of up to 100 characters.",
    "INVALID_DISPOSITION_REASON_SORT_ORDER": (
        "Enter the order as a whole number from 0 to 1,000,000."
    ),
    "DISPOSITION_REASON_NAME_EXISTS": "Another reason already has that name.",
    "DISPOSITION_REASON_NOT_FOUND": "That reason was not found.",
    "STALE_REVISION": "Someone else changed this reason. Reload the page and try again.",
    "NO_CHANGE": "Nothing was changed.",
    "INVALID_ACTIVE_STATE": INVALID_REQUEST,
}


def _deny(request, user, action):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), action)


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _unavailable(request, title="Dispositions unavailable"):
    return render(
        request,
        "inventory/dispositions.html",
        {
            "title": title,
            "error": "Dispositions could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _label(row):
    row.reason_name = row.reason.name
    row.supplier_name = row.supplier.name if row.supplier_id else ""
    row.status_label = STATUS_LABELS[row.status]
    return row


def _reasons(org_id, current=None):
    rows = disposition_reasons.active_reasons(org_id)
    if current is not None and not current.active:
        rows = [current, *rows]
    return rows


def _suppliers(org_id, current=None):
    rows = list(Supplier.objects.filter(organization_id=org_id, active=True).order_by("name", "id"))
    if current is not None and not current.active:
        rows = [current, *rows]
    return rows


def _header_form(post):
    return {
        "reason_id": post.get("reason_id", ""),
        "supplier_id": post.get("supplier_id", ""),
        "notes": post.get("notes", ""),
    }


def _header_of(row):
    return {
        "reason_id": str(row.reason_id),
        "supplier_id": str(row.supplier_id or ""),
        "notes": row.notes,
    }


def _header_command(form):
    return {
        "reason_id": form["reason_id"] or None,
        "supplier_id": form["supplier_id"] or None,
        "notes": form["notes"],
    }


def _whole(value, limit):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise CommandRefused("INVALID_QUANTITY") from None
    if not 0 <= number <= limit:
        raise CommandRefused("INVALID_QUANTITY")
    return number


_LINE_FIELDS = ("item_id", "variant_id", "unit_conversion_id", "quantity", "location_id")


def _entered(post, index):
    """One line's fields as entered, or None for a wholly empty row.

    The groups of a saved line are kept while the line still says what they were chosen for;
    otherwise they are left empty and filled again (MOV-2).
    """
    prefix = f"line-{index}-"
    if prefix + "target" in post:
        item_id, _slash, variant_id = post.get(prefix + "target", "").partition("/")
    else:
        item_id, variant_id = post.get(prefix + "item", ""), post.get(prefix + "variant", "")
    row = {
        "item_id": item_id,
        "variant_id": variant_id,
        "unit_conversion_id": post.get(prefix + "unit", ""),
        "quantity": post.get(prefix + "quantity", ""),
        "location_id": post.get(prefix + "location", ""),
    }
    if not any(value.strip() for value in row.values()):
        return None
    row.update(stock_context.posted_group(post, prefix))
    picks = []
    basis = post.get(prefix + "basis", "")
    if basis and basis == _basis(row) and post.get(prefix + "resuggest") != "1":
        for number in range(_number(post.get(prefix + "pick_count"), ledger.MAX_LINES)):
            quantity = post.get(f"{prefix}pick-{number}-quantity", "").strip()
            if quantity not in ("", "0"):
                picks.append(f"{post.get(f'{prefix}pick-{number}-balance', '')} {quantity}")
    row["picks"] = "\n".join(picks)
    return row


def _basis(row):
    """What a line's groups were chosen for."""
    return "|".join(str(row[name] or "").strip() for name in _LINE_FIELDS)


def _number(value, limit):
    try:
        return max(0, min(int(value), limit))
    except (TypeError, ValueError):
        return 0


def _picks(text):
    picks = []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) != 2:
            raise CommandRefused("INVALID_PICKS")
        picks.append(
            {"balance_id": parts[0], "quantity": _whole(parts[1], allocation.MAX_QUANTITY)}
        )
    return picks


def _line_rows(post):
    """The filled line rows: item, variant, unit, entered quantity, location and picks.

    Only a wholly empty row is padding. A partly filled row is kept so validation refuses it rather
    than silently dropping what the user entered.
    """
    try:
        count = int(post.get("line_count", "0"))
    except ValueError:
        raise CommandRefused("INVALID_LINES") from None
    if not 0 <= count <= dispositions.MAX_LINES:
        raise CommandRefused("INVALID_LINES")
    lines = []
    for index in range(count):
        row = _entered(post, index)
        if row is None:
            continue
        lines.append(
            {
                **row,
                "variant_id": row["variant_id"] or None,
                "unit_conversion_id": row["unit_conversion_id"] or None,
                "quantity": _whole(row["quantity"], units.MAX_ENTERED_QUANTITY),
                "picks": _picks(row["picks"]),
            }
        )
    return lines


def _raw_line_rows(post):
    """The entered rows without validation, for redisplay after a malformed submission."""
    try:
        count = int(post.get("line_count", "0"))
    except ValueError:
        count = 0
    count = max(0, min(count, dispositions.MAX_LINES))
    rows = (_entered(post, index) for index in range(count))
    return [row for row in rows if row is not None]


def _with_suggestions(user, lines):
    """Fill blank picks from the usable-stock suggestion; manual picks are never replaced.

    The target lookup locks its catalog rows, so it runs in a short transaction even though this
    happens while rendering an editor rather than inside a command.
    """
    with transaction.atomic():
        for line in lines:
            if line["picks"]:
                continue
            chosen = stock_context.chosen_picks(user, line, line, line["location_id"])
            if chosen is not None:
                line["picks"] = chosen
                continue
            base = dispositions._base_quantity(user.organization_id, line)
            selection = allocation.suggest(
                user,
                operation="DISPOSITION",
                item_id=line["item_id"],
                variant_id=line["variant_id"],
                location_id=line["location_id"],
                quantity=base,
            )
            line["picks"] = [
                {"balance_id": item.balance_id, "quantity": item.quantity}
                for item in selection.lines
            ]
    return [
        {name: value for name, value in line.items() if name in dispositions.LINE_FIELDS}
        for line in lines
    ]


def _choices(user, access, lines=()):
    """Items, variants, units, and the locations where the user may dispose of stock (IAZ-5)."""
    org_id = user.organization_id
    named_items = {str(line["item_id"]) for line in lines}
    named_variants = {str(line["variant_id"]) for line in lines if line["variant_id"]}
    named_units = {str(line["unit_conversion_id"]) for line in lines if line["unit_conversion_id"]}
    named_locations = {str(line["location_id"]) for line in lines}
    items = [
        item
        for item in CatalogItem.objects.filter(
            organization_id=org_id,
            kind="INVENTORY",
            tracking_mode__in=("CONSUMABLE", "RETURNABLE"),
        ).order_by("name", "internal_id")
        if item.active or str(item.pk) in named_items
    ]
    variants = {}
    for variant in CatalogVariant.objects.filter(organization_id=org_id, item__in=items).order_by(
        "internal_id"
    ):
        variants.setdefault(variant.item_id, []).append(variant)
    target_choices = []
    for item in items:
        if item.pk in variants:
            for variant in variants[item.pk]:
                if variant.active or str(variant.pk) in named_variants:
                    target_choices.append(ItemChoice(f"{item.pk}/{variant.pk}", item, variant))
        else:
            target_choices.append(ItemChoice(str(item.pk), item))
    targets, ambiguous_targets, ambiguous_target_labels = choice_options(target_choices)
    unit_choices = [
        (
            str(found.pk),
            f"{found.item.name}: {found.unit} ({found.base_quantity} {found.base_unit})",
        )
        for found in UnitConversion.objects.filter(organization_id=org_id)
        .select_related("item")
        .order_by("item__name", "unit")
        if found.state == "ACTIVE" or str(found.pk) in named_units
    ]
    locations = [
        (str(found.pk), found.name)
        for found in StorageLocation.objects.filter(organization_id=org_id).order_by("name", "id")
        if (
            found.state == "ACTIVE"
            and found.kind != "IN_TRANSIT"
            and access.may("adjust", found.pk)
        )
        or str(found.pk) in named_locations
    ]
    return {
        "targets": targets,
        "ambiguous_targets": ambiguous_targets,
        "ambiguous_target_labels": ambiguous_target_labels,
        "units": unit_choices,
        "locations": locations,
    }


def _candidate_groups(user, access, line):
    """The groups at a line's location/target that the viewer may see (MOV-11, IAZ-5)."""
    try:
        item_id = canonical_id(line["item_id"])
        location_id = canonical_id(line["location_id"])
        variant_id = canonical_id(line["variant_id"]) if line.get("variant_id") else None
    except (KeyError, TypeError, ValueError):
        return []
    if not access.may("view_stock", location_id):
        return []
    item = CatalogItem.objects.filter(organization_id=user.organization_id, pk=item_id).first()
    if item is None:
        return []
    from cya.inventory import holds

    rows = list(
        StockBalance.objects.filter(
            organization_id=user.organization_id,
            item=item,
            variant_id=variant_id,
            location_id=location_id,
            quantity__gt=0,
        )
        .select_related("location")
        .order_by("expiry", "lot", "id")
    )
    today = stock.agency_today(user.organization)
    held = holds.held_quantities(rows)
    found = []
    for row in rows:
        reasons = stock.unusable_reasons(
            expiry=row.expiry,
            location_kind=row.location.kind,
            today=today,
            held=held.get(str(row.pk), 0) > 0,
        )
        labels = ", ".join(stock.REASON_LABELS[reason] for reason in reasons)
        found.append(
            {
                "balance_id": str(row.pk),
                "label": (
                    f"{row.lot or 'No lot'} / "
                    f"{row.expiry.isoformat() if row.expiry else 'No expiry'}"
                    f" — {row.quantity} {item.base_unit}"
                    f"{', ' if labels else ''}{labels}"
                ),
                "quantity": row.quantity,
                "held_quantity": held.get(str(row.pk), 0),
            }
        )
    return found


def _with_picked(candidates, picks):
    """Each group with how much of it the line takes; a group taken from that is no longer listed
    is kept, so that saving does not silently drop it."""
    if isinstance(picks, str):
        taken = dict(line.split(maxsplit=1) for line in picks.splitlines())
    else:
        taken = {pick["balance_id"]: pick["quantity"] for pick in picks}
    for group in candidates:
        group["taken"] = taken.pop(group["balance_id"], "")
    gone = [
        {"balance_id": balance_id, "label": "A stock group not shown here", "taken": quantity}
        for balance_id, quantity in taken.items()
    ]
    return [*candidates, *gone]


def _blank_row():
    return {
        "item_id": "",
        "variant_id": "",
        "unit_conversion_id": "",
        "quantity": "",
        "location_id": "",
        "picks": "",
    }


def _started_rows(started):
    """The first row, filled with what the user chose on the stock page (issue #796)."""
    if not started.item_id:
        return []
    row = {
        **_blank_row(),
        "item_id": started.item_id,
        "variant_id": started.variant_id,
        "location_id": started.location_id,
    }
    return [{**row, **started.group_fields()}]


def _pad_rows(rows, count=5):
    rows = list(rows)
    while len(rows) < count:
        rows.append(_blank_row())
    return rows


def _line_values(rows):
    """Saved lines back into the editor's row shape, with their picks as text."""
    values = []
    for line in rows:
        picks = "\n".join(
            f"{pick.balance_id} {pick.quantity}"
            for pick in sorted(line.picks.all(), key=lambda pick: pick.pick_number)
        )
        values.append(
            {
                "item_id": str(line.item_id),
                "variant_id": str(line.variant_id or ""),
                "unit_conversion_id": str(line.unit_conversion_id or ""),
                "quantity": line.quantity,
                "location_id": str(line.location_id),
                "picks": picks,
            }
        )
    return values


def _editor(user, access, rows, lines=(), *, reason=None, supplier=None):
    choices = _choices(user, access, _line_values(lines))
    shown = []
    for line in rows:
        row = dict(line)
        row["target"] = str(row["item_id"] or "") + (
            f"/{row['variant_id']}" if row["variant_id"] else ""
        )
        row["candidates"] = _with_picked(_candidate_groups(user, access, line), row["picks"])
        shown.append(row)
    stock_context.describe_groups(user, shown)
    for row in shown:
        # The groups are listed to choose from, even when none could be suggested, unless the line
        # still offers to take all of it from the group chosen on the stock page.
        listed = row["candidates"] and row["quantity"] and (row["picks"] or not row.get("group"))
        row["basis"] = _basis(row) if listed else ""
    candidates = [row["candidates"] for row in shown]
    shown = preserve_ambiguous_draft_choices(
        _pad_rows(shown), lines, choices["ambiguous_target_labels"]
    )
    return {
        "rows": shown,
        "reason_choices": _reasons(user.organization_id, reason),
        "supplier_choices": _suppliers(user.organization_id, supplier),
        "candidates": candidates,
        **choices,
    }


def _visible(user, access, disposition_id):
    """The disposition and its lines, if the user may see it; otherwise 404."""
    try:
        disposition_id = canonical_id(disposition_id)
    except (TypeError, ValueError):
        raise Http404 from None
    row = (
        InventoryDisposition.objects.filter(organization_id=user.organization_id, pk=disposition_id)
        .select_related("reason", "supplier", "created_by")
        .first()
    )
    if row is None:
        raise Http404
    lines = list(
        InventoryDispositionLine.objects.filter(disposition=row)
        .select_related("item", "variant", "unit_conversion", "location")
        .prefetch_related("picks__balance")
        .order_by("line_number")
    )
    if not dispositions.may_view(access, row.status, {str(line.location_id) for line in lines}):
        raise Http404
    return _label(row), lines


def _may_edit(access, row, lines):
    return row.status == "DRAFT" and dispositions.may_draft(
        access, {str(line.location_id) for line in lines}
    )


def _shown_lines(access, row, lines):
    shown = (
        lines
        if row.status == "DRAFT"
        else [line for line in lines if access.may("view_stock", line.location_id)]
    )
    for line in shown:
        line.ordered_picks = sorted(line.picks.all(), key=lambda pick: pick.pick_number)
        for pick in line.ordered_picks:
            pick.label = (
                f"{pick.balance.lot or 'No lot'} / "
                f"{pick.balance.expiry.isoformat() if pick.balance.expiry else 'No expiry'}"
            )
    return shown


def _history(access, row):
    events = list(
        InventoryDispositionEvent.objects.filter(disposition=row)
        .select_related("actor_user")
        .order_by("sequence")
    )
    shown = []
    for event in events:
        # IAZ-5: an earlier version may name locations this viewer cannot see. A version whose
        # lines are all absent is itself absent, not a redacted shell; a genuinely empty version
        # has no location to leak. Number the versions shown consecutively so gaps reveal nothing.
        lines = [
            line
            for line in event.snapshot["lines"]
            if access.may("view_stock", line["location_id"])
        ]
        if event.snapshot["lines"] and not lines:
            continue
        shown.append(
            {
                "sequence": len(shown) + 1,
                "label": EVENT_LABELS.get(event.event_type, event.event_type),
                "recorded_at": event.recorded_at,
                "actor": event.actor_user.display_name,
                "status": STATUS_LABELS[event.snapshot["status"]],
                "reason": event.snapshot["reason_name"],
                "supplier": event.snapshot["supplier_name"],
                "notes": event.snapshot["notes"],
                "lines": lines,
            }
        )
    return shown


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def disposition_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = dispositions.Access(user)
        if not (
            access.anywhere("adjust")
            or access.anywhere("view_stock")
            or stock.allowed_at_root(user, "adjust")
            or stock.allowed_at_root(user, "view_stock")
        ):
            return _deny(request, user, "VIEW_INVENTORY_DISPOSITIONS")
        shown = request.GET.get("show", "drafts")
        if shown not in FILTERS:
            shown = "drafts"
        show_archived = request.GET.get("archived") == "1"
        found = dispositions.visible_dispositions(user, FILTERS[shown], show_archived=show_archived)
        rows = backdating_entry.mark_backdated([_label(row) for row in found])
        creators = {
            str(found.pk): found.display_name
            for found in User.objects.filter(
                organization_id=user.organization_id,
                pk__in={row.created_by_id for row in rows},
            )
        }
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("disposition list unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    for row in rows:
        row.creator_name = creators.get(str(row.created_by_id), "")
    return render(
        request,
        "inventory/dispositions.html",
        {
            "title": "Dispositions",
            "rows": rows,
            "shown": shown,
            "show_archived": show_archived,
            "may_adjust": access.anywhere("adjust"),
            "may_manage_reasons": stock.allowed_at_root(user, "inventory_settings"),
        },
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def disposition_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = dispositions.Access(user)
        if not (access.anywhere("adjust") or stock.allowed_at_root(user, "adjust")):
            return _deny(request, user, "CREATE_INVENTORY_DISPOSITION")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("disposition new unavailable (%s)", type(error).__name__)
        return _unavailable(request)
    error, status = None, 200
    header = {"reason_id": "", "supplier_id": "", "notes": ""}
    rows = []
    if request.method != "POST":
        try:
            rows = _started_rows(stock_context.from_query(user, request.GET))
        except (DatabaseError, AuthorizationUnavailable, ValueError):
            logger.error("disposition form unavailable")
            return _unavailable(request)
    if request.method == "POST":
        header = _header_form(request.POST)
        try:
            rows = _line_rows(request.POST)
            if request.POST.get("action", "") != "save":
                raise CommandRefused("INVALID_ACTION")
            lines = _with_suggestions(user, rows)
            context = _context(user, _operation_id(request))
        except CommandDenied:
            return _forbidden(request)
        except (DatabaseError, AuthorizationUnavailable):
            logger.error("disposition form unavailable")
            return _unavailable(request)
        except (CommandRefused, ValueError):
            error, status = INVALID_REQUEST, 400
            if not rows:
                rows = _raw_line_rows(request.POST)
        else:

            def command():
                return dispositions.create_disposition(
                    header=_header_command(header), lines=lines, **context
                )

            error, refused, result = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                target = reverse("inventory-disposition", args=[result.body["disposition_id"]])
                return HttpResponseRedirect(f"{target}?saved=1")
            status = refused
    try:
        editor = _editor(user, access, rows)
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("disposition form unavailable")
        return _unavailable(request)
    context = {
        "title": "New disposition",
        "editing": True,
        "header": header,
        "error": error,
        "saved": request.GET.get("saved") if error is None else None,
        "operation_id": str(uuid.uuid4()),
        "line_count": max(5, len(rows)),
        **editor,
    }
    return render(request, "inventory/disposition.html", context, status=status)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def disposition_detail(request, disposition_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status, message = None, 200, None
    rows = None
    header = None
    try:
        access = dispositions.Access(user)
        row, lines = _visible(user, access, disposition_id)
        can_edit = _may_edit(access, row, lines)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("disposition unavailable (%s)", type(failure).__name__)
        return _unavailable(request)
    if request.method == "POST":
        action = request.POST.get("action", "")
        if not can_edit:
            return _forbidden(request)
        if action not in {"save", "post", "discard"}:
            # Only the editor's own buttons act; anything else changes nothing.
            error, status = INVALID_REQUEST, 400
        else:
            try:
                context = _context(user, _operation_id(request))
                revision = int(request.POST.get("revision") or 0)
                if action == "save":
                    header = _header_form(request.POST)
                    rows = _line_rows(request.POST)
                    values = _with_suggestions(user, rows)

                    def command():
                        return dispositions.update_disposition(
                            disposition_id=str(row.pk),
                            revision=revision,
                            header=_header_command(header),
                            lines=values,
                            **context,
                        )

                elif action == "post":

                    def command():
                        return dispositions.post_disposition(
                            disposition_id=str(row.pk),
                            revision=revision,
                            **backdating_entry.entered(request.POST, reason=False),
                            **context,
                        )

                else:

                    def command():
                        return dispositions.discard_disposition(
                            disposition_id=str(row.pk), revision=revision, **context
                        )

            except CommandDenied:
                return _forbidden(request)
            except (DatabaseError, AuthorizationUnavailable):
                logger.error("disposition change unavailable")
                return _unavailable(request)
            except (CommandRefused, ValueError):
                error, status = INVALID_REQUEST, 400
                if action == "save" and not rows:
                    rows = _raw_line_rows(request.POST)
            else:
                error, refused, _result = _run(request, user, command, REFUSALS)
                if refused == 403 and action == "post" and backdating_entry.backdated(request.POST):
                    error = backdating_entry.DENIED
                elif refused == 403:
                    return _forbidden(request)
                if error is None:
                    done = {"post": "posted", "discard": "discarded"}
                    target = reverse("inventory-disposition", args=[row.pk])
                    return HttpResponseRedirect(f"{target}?saved={done.get(action, '1')}")
                status = refused
            try:
                row, lines = _visible(user, access, disposition_id)
                can_edit = _may_edit(access, row, lines)
            except (DatabaseError, AuthorizationUnavailable, ValueError):
                return _unavailable(request)
    try:
        context = {
            "title": f"Disposition: {row.reason_name}",
            "row": row,
            "lines": _shown_lines(access, row, lines),
            "editing": can_edit,
            "history": _history(access, row),
            "error": error,
            "message": message,
            "saved": request.GET.get("saved") if error is None and message is None else None,
            "operation_id": str(uuid.uuid4()),
        }
        if can_edit:
            if rows is None:
                rows = _line_values(lines)
            context["line_count"] = max(5, len(rows))
            context.update(
                _editor(
                    user,
                    access,
                    rows,
                    lines,
                    reason=row.reason,
                    supplier=row.supplier,
                )
                | {"header": header or _header_of(row)}
            )
            context.update(backdating_entry.context(user, request.POST))
        context["may_manage_reasons"] = stock.allowed_at_root(user, "inventory_settings")
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("disposition page unavailable")
        return _unavailable(request)
    return render(request, "inventory/disposition.html", context, status=status)


# Disposition reasons --------------------------------------------------------------------------


def _reasons_unavailable(request):
    return render(
        request,
        "inventory/disposition_reasons.html",
        {
            "title": "Disposition reasons unavailable",
            "error": "The reasons could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _reason_command(request, user, action):
    if action not in {"add", "update", "set_active"}:
        raise CommandRefused("INVALID_ACTION")
    context = _context(user, _operation_id(request))
    if action == "add":
        return lambda: disposition_reasons.create_disposition_reason(
            values={
                "name": request.POST.get("name", ""),
                "sort_order": request.POST.get("sort_order", ""),
            },
            **context,
        )
    reason_id = canonical_id(request.POST.get("reason_id", ""))
    revision = int(request.POST.get("revision", ""))
    if action == "set_active":
        state = request.POST.get("active")
        if state not in ("1", "0"):
            raise ValueError("invalid active state")
        return lambda: disposition_reasons.set_disposition_reason_active(
            reason_id=reason_id, revision=revision, active=state == "1", **context
        )
    values = {
        "name": request.POST.get("name", ""),
        "sort_order": request.POST.get("sort_order", ""),
    }
    return lambda: disposition_reasons.update_disposition_reason(
        reason_id=reason_id, revision=revision, values=values, **context
    )


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def disposition_reason_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        if not stock.allowed_at_root(user, "inventory_settings"):
            return _deny(request, user, "MANAGE_INVENTORY_DISPOSITION_REASONS")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("disposition reasons unavailable (%s)", type(error).__name__)
        return _reasons_unavailable(request)
    error, status = None, 200
    form = {}
    failed_id = None
    if request.method == "POST":
        action = request.POST.get("action", "")
        try:
            command = _reason_command(request, user, action)
        except (CommandRefused, TypeError, ValueError):
            error, status = INVALID_REQUEST, 400
        else:
            error, refused, _result = _run(request, user, command, REASON_REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(reverse("inventory-disposition-reasons") + "?saved=1")
            status = refused
        if action == "add":
            form = {
                "name": request.POST.get("name", ""),
                "sort_order": request.POST.get("sort_order", ""),
            }
        else:
            failed_id = request.POST.get("reason_id", "")
    try:
        rows = list(
            InventoryDispositionReason.objects.filter(
                organization_id=user.organization_id
            ).order_by("-active", "sort_order", "name", "id")
        )
        events = list(
            InventoryDispositionReasonEvent.objects.filter(organization_id=user.organization_id)
            .select_related("actor_user", "reason")
            .order_by("-recorded_at", "-id")[:50]
        )
    except DatabaseError:
        logger.error("disposition reasons unavailable")
        return _reasons_unavailable(request)
    for event in events:
        event.label = EVENT_LABELS.get(event.event_type, event.event_type)
    return render(
        request,
        "inventory/disposition_reasons.html",
        {
            "title": "Disposition reasons",
            "rows": rows,
            "events": events,
            "error": error,
            "form": form,
            "failed_id": failed_id,
            "saved": request.GET.get("saved") if error is None else None,
            "operation_id": str(uuid.uuid4()),
        },
        status=status,
    )
