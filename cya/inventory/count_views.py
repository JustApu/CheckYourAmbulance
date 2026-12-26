"""Count pages (SPEC 10.10 CNT-1 to CNT-3, IAZ-1, IAZ-5; issue #598).

The list shows the counts whose scope location the user may view stock at; a count the user may
not see is not found (IAZ-5). Every change goes through cya.inventory.counts, which checks the
grants again.

The **count sheet** is blind: it lists the worklist captured when the session opened (each stock
group's location, item or variant, lot and expiry) and never a balance or an expected quantity
while it is open. A user enters a counted quantity or marks a listed group not found, adds
stock that is not listed as an unexpected line, and corrects a recorded line by entering it again,
which records a new line that replaces it. Each save is one command, so several people count
together and progress is kept as they go.

A **finished** count is reviewed here (CNT-4, issue #599): a user with adjust and view stock at its
scope location reconciles it, and each current line the user may see shows its counted, expected
and difference from the latest run, its discrepancies and adjustment, and the derived badges
(needs review, conflict, recount pending or done), with *Adjust* and *Mark for recount* where the
user has adjust at the line's location (cya.inventory.reconciliation).

A refused list or form is audited (section 3.4); reading is not.
"""

import logging
import re
import uuid

from django.db import DatabaseError
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable, canonical_id
from cya.core.audit_commands import CommandRefused
from cya.inventory import counts, reconciliation, stock, stock_context
from cya.inventory.catalog_views import _context, _operation_id, _run
from cya.inventory.item_labels import ItemChoice, item_label, safe_choice_options
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    InventoryCount,
    InventoryCountEvent,
    InventoryCountGroup,
    InventoryCountLine,
    StorageLocation,
)
from cya.routing.modules import INVENTORY, require_module

logger = logging.getLogger(__name__)
EXTRA_ROWS = 3
KIND_LABELS = {"SPOT": "Spot count", "SESSION": "Count session"}
STATUS_LABELS = {"OPEN": "Open", "FINISHED": "Finished", "CANCELLED": "Cancelled"}
FINDING_LABELS = {"COUNTED": "Counted", "UNEXPECTED": "Unexpected", "NOT_FOUND": "Not found"}
EVENT_LABELS = {
    "OPENED": "Opened",
    "LINES_RECORDED": "Counts recorded",
    "FINISHED": "Finished",
    "CANCELLED": "Cancelled",
    "RECONCILED": "Reconciled",
    "ADJUSTED": "Line adjusted",
    "RECOUNT_REQUESTED": "Recount requested",
}
FILTERS = {"open": ("OPEN",), "finished": ("FINISHED",), "cancelled": ("CANCELLED",)}
COUNT_ACTIONS = frozenset({"record", "finish", "cancel"})
REVIEW_ACTIONS = frozenset({"reconcile", "adjust", "recount"})
WHOLE = re.compile(r"^[0-9]{1,12}$")
INVALID_REQUEST = "The request was not valid. Reload the page and try again."
REFUSALS = {
    "COUNT_NOT_FOUND": "That count was not found.",
    "COUNT_NOT_OPEN": "This count is no longer open.",
    "STALE_REVISION": "Someone changed this count. Review it and try again.",
    "COUNT_HAS_NO_LINES": "Record at least one count before finishing.",
    "CANCEL_REASON_REQUIRED": "Give a reason for cancelling the count.",
    "INVALID_REASON": "Enter a reason of up to 2,000 characters.",
    "INVALID_COUNT": "The count details were not valid.",
    "INVALID_SCOPE": "Choose a category or an item, not both.",
    "LOCATION_REQUIRED": "Choose the location to count.",
    "INVALID_CATEGORY": "Choose a category from the list.",
    "INVALID_TITLE": "Enter a title of up to 200 characters on one line.",
    "INVALID_NOTE": "Enter a note of up to 2,000 characters.",
    "COUNT_SCOPE_TOO_LARGE": (
        "There are too many stock groups in that scope. Count a smaller location, a category "
        "or an item."
    ),
    "NO_LINES": "Enter at least one count.",
    "INVALID_LINES": "Save at most 100 counts at a time.",
    "INVALID_LINE": "A count was not valid. Choose an item and a location for each extra row.",
    "INVALID_QUANTITY": "Enter each count as a whole number, 0 or more.",
    "NOT_FOUND_QUANTITY": "A group marked not found is counted as 0. Leave its quantity empty.",
    "INVALID_LOT": "Enter a lot of up to 100 characters on one line.",
    "INVALID_EXPIRY": "Enter the expiration date as a date.",
    "COUNT_GROUP_NOT_FOUND": "A listed stock group was not found on this count.",
    "LINE_NOT_FOUND": "A recorded count was not found.",
    "CORRECTION_IDENTITY_MISMATCH": (
        "A correction keeps the stock group it corrects. To fix a wrong lot or item, correct "
        "that count to 0 and record the right stock separately."
    ),
    "LINE_ALREADY_REPLACED": (
        "Someone corrected a count you changed. Reload the sheet and enter it again."
    ),
    "DUPLICATE_COUNT_LINE": (
        "That stock is already counted. Reload the sheet and correct its recorded count instead."
    ),
    "COUNT_TOO_MANY_LINES": "This count has too many lines.",
    "LOCATION_NOT_FOUND": "A location was not found.",
    "LOCATION_RETIRED": "A location is retired.",
    "LOCATION_NOT_COUNTABLE": "Stock in transit is not counted here.",
    "OUT_OF_SCOPE_LOCATION": "A location is outside this count's scope.",
    "OUT_OF_SCOPE_ITEM": "An item is outside this count's scope.",
    "OUT_OF_SCOPE_CATEGORY": "An item is outside this count's category.",
    "CATALOG_ITEM_NOT_FOUND": "An item was not found in the catalog.",
    "CATALOG_VARIANT_NOT_FOUND": "A variant was not found for its item.",
    "VARIANT_REQUIRED": "Choose a variant for an item that has variants.",
    "ITEM_NOT_STOCKED": "Only inventory items are counted.",
    "ITEM_IS_ASSET": "Individually tracked property is not counted as stock.",
    "COUNT_NOT_FINISHED": "Only a finished count is reconciled.",
    "LINES_NOT_VISIBLE": (
        "Some lines are at locations where you may not view stock, so you cannot reconcile this "
        "count. Ask someone who may view them all."
    ),
    "LINE_NOT_CURRENT": "That line was corrected. Review the current line instead.",
    "NOT_RECONCILED": "Reconcile the count before adjusting it.",
    "RECONCILIATION_STALE": (
        "The ledger changed at or before this line's count. Reconcile again, then adjust."
    ),
    "NO_DIFFERENCE": "This line has no difference to adjust.",
    "LINE_ALREADY_ADJUSTED": "This line is already adjusted.",
    "SUPERSEDED_BY_LATER_COUNT": (
        "A later count counted this stock. Adjust from the later count instead."
    ),
    "ADJUSTED_SINCE_COUNTED": (
        "This stock was adjusted after this line was counted. Mark it for recount instead."
    ),
    "WOULD_GO_NEGATIVE": "This adjustment would take the stock below zero. Nothing was changed.",
    "STOCK_HELD": "This adjustment would take held stock. Release the hold first.",
    "ADJUSTMENT_REASON_REQUIRED": "Enter the reason for the adjustment.",
    "RECOUNT_REASON_REQUIRED": "Enter the reason for the recount.",
    "RECOUNT_ALREADY_REQUESTED": "This line is already marked for recount.",
}


def _deny(request, user, action):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(request, user, navigation.roles_for(user), action)


def _unavailable(request, template):
    return render(
        request,
        template,
        {
            "title": "Counts unavailable",
            "error": "Counts could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _may_count(user, access):
    """Manage stock and view stock at the same active location, one or more, or both at the
    agency root (CNT-1, IAZ-1): the count sheet lists the location's stock groups."""
    return counts.may_count_anywhere(access) or (
        stock.allowed_at_root(user, "manage_stock") and stock.allowed_at_root(user, "view_stock")
    )


def _target_label(item, variant):
    return item_label(item, variant)


def _group_text(lot, expiry):
    """A stock group's lot and expiry; ``expiry`` is a date or an ISO date string."""
    if hasattr(expiry, "isoformat"):
        expiry = expiry.isoformat()
    return f"Lot {lot or 'none'}, expires {expiry or 'unknown'}"


def _scope_text(row):
    text = row.location.name + " and everything beneath it"
    if row.kind == "SPOT":
        return row.location.name
    if row.category:
        return f"{text}; category {row.category}"
    if row.item_id:
        target = _target_label(row.item, row.variant) if row.variant_id else row.item.name
        return f"{text}; {target}"
    return text


def _label(row):
    row.kind_label = KIND_LABELS[row.kind]
    row.status_label = STATUS_LABELS[row.status]
    row.scope_label = _scope_text(row)
    return row


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD"])
def count_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = counts.Access(user)
        may_count = _may_count(user, access)
        # A grant at the agency root counts even before any location exists (IAZ-1).
        if not (
            may_count or access.anywhere("view_stock") or stock.allowed_at_root(user, "view_stock")
        ):
            return _deny(request, user, "VIEW_INVENTORY_COUNTS")
        shown = request.GET.get("show", "open")
        if shown not in FILTERS and shown not in reconciliation.REVIEW_FILTERS:
            shown = "open"
        show_archived = request.GET.get("archived") == "1"
        if shown in FILTERS:
            rows, more = counts.visible_counts(user, FILTERS[shown], show_archived=show_archived)
        else:
            # CNT-4: finished counts awaiting reconciliation, needing review, or with a recount
            # pending, as the viewer may see them (IAZ-5).
            rows, more = reconciliation.filtered_counts(user, shown)
        rows = [_label(row) for row in rows]
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("count list unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/counts.html")
    return render(
        request,
        "inventory/counts.html",
        {
            "title": "Counts",
            "rows": rows,
            "more": more,
            "shown": shown,
            "show_archived": show_archived,
            "may_count": may_count,
        },
    )


# Forms ----------------------------------------------------------------------------------------


def _countable_locations(user, access, within=None):
    """Active locations that are not in transit where the user may manage stock and view stock
    (CNT-1, IAZ-1), and, with ``within``, inside that scope."""
    return [
        (str(found.pk), found.name)
        for found in StorageLocation.objects.filter(
            organization_id=user.organization_id, state="ACTIVE"
        )
        .exclude(kind="IN_TRANSIT")
        .order_by("name", "id")
        if counts.may_count_at(access, found.pk)
        and (within is None or counts.within(access, found.pk, within))
    ]


def _targets(user, *, scope=None, whole_items=False):
    """Countable targets: inventory items that are not individual property, and their variants
    (CAT-2). With ``whole_items`` an item with variants is also offered as a whole (a scope).
    With ``scope`` only the targets inside a count's item or category narrowing."""
    items = CatalogItem.objects.filter(organization_id=user.organization_id, kind="INVENTORY")
    items = list(items.exclude(tracking_mode="INDIVIDUAL").order_by("name", "internal_id"))
    if scope is not None and scope.item_id:
        items = [item for item in items if item.pk == scope.item_id]
    if scope is not None and scope.category:
        items = [item for item in items if item.category == scope.category]
    variants = {}
    for variant in CatalogVariant.objects.filter(
        organization_id=user.organization_id, item__in=items
    ).order_by("internal_id"):
        if scope is not None and scope.variant_id and variant.pk != scope.variant_id:
            continue
        variants.setdefault(variant.item_id, []).append(variant)
    target_choices = []
    for item in items:
        if item.pk in variants:
            if whole_items:
                target_choices.append(ItemChoice(str(item.pk), item, suffix="all variants"))
            for variant in variants[item.pk]:
                target_choices.append(ItemChoice(f"{item.pk}/{variant.pk}", item, variant))
        elif not (scope is not None and scope.variant_id):
            target_choices.append(ItemChoice(str(item.pk), item))
    return safe_choice_options(target_choices)


def _categories(user):
    return sorted(
        {
            category
            for category in CatalogItem.objects.filter(
                organization_id=user.organization_id, kind="INVENTORY"
            )
            .exclude(tracking_mode="INDIVIDUAL")
            .values_list("category", flat=True)
            if category
        }
    )


def _split(target):
    item_id, _slash, variant_id = (target or "").partition("/")
    return item_id or None, variant_id or None


def _whole(value):
    """A whole number as entered, or None for an empty field; anything else is a bad request."""
    value = (value or "").strip()
    if not value:
        return None
    if not WHOLE.match(value):
        raise ValueError("not a whole number")
    return int(value)


SCOPE_FORM = ("location_id", "scope", "category", "target", "title", "note")


def _scope_command(form):
    """The scope as the command takes it: only the narrowing chosen (CNT-1)."""
    if form["scope"] not in ("all", "category", "item"):
        raise ValueError("unknown scope")
    item_id, variant_id = _split(form["target"]) if form["scope"] == "item" else (None, None)
    return {
        "location_id": form["location_id"] or None,
        "category": form["category"] if form["scope"] == "category" else "",
        "item_id": item_id,
        "variant_id": variant_id,
        "title": form["title"],
        "note": form["note"],
    }


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def count_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = counts.Access(user)
        if not counts.may_count_anywhere(access):
            return _deny(request, user, "OPEN_INVENTORY_COUNT")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("count form unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/count_new.html")
    error, status = None, 200
    form = {"scope": "all"}
    if request.method == "POST":
        form = {field: request.POST.get(field, "") for field in SCOPE_FORM}
        try:
            if request.POST.get("action") != "open":
                raise ValueError("unknown action")
            context = _context(user, _operation_id(request))
            scope = _scope_command(form)
        except (CommandRefused, ValueError):
            error, status = INVALID_REQUEST, 400
        else:
            error, refused, result = _run(
                request, user, lambda: counts.open_count(scope=scope, **context), REFUSALS
            )
            if refused == 403:
                return _forbidden(request)
            if error is None:
                target = reverse("inventory-count", args=[result.body["count_id"]])
                return HttpResponseRedirect(target + "?saved=opened")
            status = refused
    try:
        targets, ambiguous_targets = _targets(user, whole_items=True)
        choices = {
            "locations": _countable_locations(user, access),
            "categories": _categories(user),
            "targets": targets,
            "ambiguous_targets": ambiguous_targets,
        }
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("count form unavailable")
        return _unavailable(request, "inventory/count_new.html")
    return render(
        request,
        "inventory/count_new.html",
        {
            "title": "Open a count session",
            "form": form,
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **choices,
        },
        status=status,
    )


SPOT_FORM = ("location_id", "target", "lot", "expiry", "quantity", "note")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def spot_new(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    try:
        access = counts.Access(user)
        if not counts.may_count_anywhere(access):
            return _deny(request, user, "RECORD_INVENTORY_SPOT_COUNT")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("spot count form unavailable (%s)", type(error).__name__)
        return _unavailable(request, "inventory/count_spot.html")
    error, status = None, 200
    form = {}
    if request.method == "POST":
        form = {field: request.POST.get(field, "") for field in SPOT_FORM}
        try:
            if request.POST.get("action") != "record":
                raise ValueError("unknown action")
            context = _context(user, _operation_id(request))
            item_id, variant_id = _split(form["target"])
            quantity = _whole(form["quantity"])
            line = {
                "location_id": form["location_id"] or None,
                "item_id": item_id,
                "variant_id": variant_id,
                "lot": form["lot"],
                "expiry": form["expiry"].strip() or None,
                "quantity": quantity,
                "note": form["note"],
            }
        except (CommandRefused, ValueError):
            error, status = INVALID_REQUEST, 400
        else:
            error, refused, result = _run(
                request, user, lambda: counts.spot_count(line=line, **context), REFUSALS
            )
            if refused == 403:
                return _forbidden(request)
            if error is None:
                target = reverse("inventory-count", args=[result.body["count_id"]])
                return HttpResponseRedirect(target + "?saved=spot")
            status = refused
    try:
        if request.method != "POST":
            started = stock_context.from_query(user, request.GET)
            form = {
                "location_id": started.location_id,
                "target": started.target,
                "lot": started.lot,
                "expiry": started.expiry,
            }
        targets, ambiguous_targets = _targets(user)
        choices = {
            "locations": _countable_locations(user, access),
            "targets": targets,
            "ambiguous_targets": ambiguous_targets,
        }
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("spot count form unavailable")
        return _unavailable(request, "inventory/count_spot.html")
    return render(
        request,
        "inventory/count_spot.html",
        {
            "title": "Record a spot count",
            "form": form,
            "error": error,
            "operation_id": str(uuid.uuid4()),
            **choices,
        },
        status=status,
    )


# A count --------------------------------------------------------------------------------------


def _visible(user, access, count_id):
    """The count, if ``user`` may see it; otherwise not found (IAZ-5)."""
    try:
        count_id = canonical_id(count_id)
    except (TypeError, ValueError):
        raise Http404 from None
    row = (
        InventoryCount.objects.filter(organization_id=user.organization_id, pk=count_id)
        .select_related("location", "item", "variant", "opened_by", "finished_by", "cancelled_by")
        .first()
    )
    if row is None or not counts.may_view(access, row):
        raise Http404
    return _label(row)


def _lines(row):
    return list(
        InventoryCountLine.objects.filter(count=row)
        .select_related("location", "item", "variant", "counter")
        .order_by("line_number")
    )


def _sheet(user, access, row, lines):
    """The worklist rows and recorded lines the user may see, with no quantity on hand (blind).

    Each worklist row carries its current line, if any, and whether the user may record there.
    """
    groups = list(
        InventoryCountGroup.objects.filter(count=row)
        .select_related("location", "item", "variant")
        .order_by("group_number")
    )
    current = {str(line.pk): line for line in counts.current_lines(lines)}
    by_group = {str(line.group_id): line for line in current.values() if line.group_id}
    replaced_by = {str(line.replaces_id): line for line in lines if line.replaces_id}
    open_session = row.kind == "SESSION" and row.status == "OPEN"
    shown_groups = []
    for group in groups:
        if not access.may("view_stock", group.location_id):
            continue
        group.target_label = _target_label(group.item, group.variant)
        group.group_label = _group_text(group.lot, group.expiry)
        group.current = by_group.get(str(group.pk))
        group.recordable = open_session and counts.may_count_at(access, group.location_id)
        shown_groups.append(group)
    shown_lines = []
    for line in lines:
        if not access.may("view_stock", line.location_id):
            continue
        line.target_label = _target_label(line.item, line.variant)
        line.group_label = _group_text(line.lot, line.expiry)
        line.finding_label = FINDING_LABELS[line.finding]
        line.is_current = str(line.pk) in current
        replacement = replaced_by.get(str(line.pk))
        # A replacement has its line's identity, so its location; checked all the same.
        line.replaced_by_line = (
            replacement
            if replacement and access.may("view_stock", replacement.location_id)
            else None
        )
        line.correctable = (
            open_session
            and line.is_current
            and line.group_id is None
            and counts.may_count_at(access, line.location_id)
        )
        shown_lines.append(line)
    # IAZ-5: lines are numbered among those the user may see, never by their stored number.
    for number, line in enumerate(shown_lines, start=1):
        line.shown_number = number
    return shown_groups, shown_lines


def _history(access, row, numbers):
    """The count's events, oldest first, with the lines each recorded where the user may view
    stock (IAZ-5). The worklist is summarised by the number of its groups the user may see.

    Nothing about stock at locations the user may not view is shown or counted: an event that
    recorded only such lines is left out, events are numbered among those shown, and lines carry
    their number among the visible lines (``numbers``, from the sheet)."""
    events = list(
        InventoryCountEvent.objects.filter(count=row)
        .select_related("actor_user")
        .order_by("sequence")
    )
    org_id = row.organization_id
    item_ids, variant_ids, location_ids = set(), set(), set()
    for event in events:
        for line in event.snapshot["lines"]:
            if not access.may("view_stock", line["location_id"]):
                continue
            item_ids.add(line["item_id"])
            location_ids.add(line["location_id"])
            if line["variant_id"]:
                variant_ids.add(line["variant_id"])
    items = {
        str(found.pk): found
        for found in CatalogItem.objects.filter(organization_id=org_id, pk__in=item_ids)
    }
    variants = {
        str(found.pk): found
        for found in CatalogVariant.objects.filter(organization_id=org_id, pk__in=variant_ids)
    }
    locations = {
        str(found.pk): found
        for found in StorageLocation.objects.filter(organization_id=org_id, pk__in=location_ids)
    }
    shown = []
    for event in events:
        values = event.snapshot
        lines = []
        for line in values["lines"]:
            if not access.may("view_stock", line["location_id"]):
                continue
            item = items.get(line["item_id"])
            variant = variants.get(line["variant_id"] or "")
            location = locations.get(line["location_id"])
            lines.append(
                {
                    "number": numbers.get(line["line_id"], ""),
                    "target": _target_label(item, variant) if item else "",
                    "location": location.name if location else "",
                    "group": _group_text(line["lot"], line["expiry"]),
                    "quantity": line["counted_quantity"],
                    "base_unit": item.base_unit if item else "",
                    "finding": FINDING_LABELS[line["finding"]],
                    "replaces": line["replaces_line_id"],
                }
            )
        if event.event_type == "LINES_RECORDED" and not lines:
            continue
        subject = None
        if event.event_type in ("ADJUSTED", "RECOUNT_REQUESTED"):
            # A line the user may not see is not shown or counted (IAZ-5).
            if values.get("line_id") not in numbers:
                continue
            subject = numbers[values["line_id"]]
        reconciled = differences = None
        if event.event_type == "RECONCILED":
            seen = [
                result
                for result in values["results"]
                if access.may("view_stock", result["location_id"])
            ]
            reconciled = len(seen)
            differences = sum(1 for result in seen if result["difference"])
        group_count = None
        if event.event_type == "OPENED":
            group_count = sum(
                1 for group in values["groups"] if access.may("view_stock", group["location_id"])
            )
        shown.append(
            {
                "sequence": event.sequence,
                "label": EVENT_LABELS[event.event_type],
                "recorded_at": event.recorded_at,
                "actor": event.actor_user.display_name,
                "group_count": group_count,
                "reason": values["cancel_reason"] if event.event_type == "CANCELLED" else "",
                "lines": lines,
                "subject": subject,
                "reconciled": reconciled,
                "differences": differences,
            }
        )
    return shown


def _record_values(request, groups, lines):
    """The sheet's entries as command lines: a listed group counted or marked not found (a
    correction when it already has a current line), a correction of an unexpected line, and
    the extra rows of unexpected stock. Empty fields are skipped."""
    post = request.POST
    values = []
    for group in groups:
        if not group.recordable:
            continue
        prefix = f"group-{group.pk}-"
        quantity = _whole(post.get(prefix + "quantity"))
        not_found = post.get(prefix + "not_found") == "1"
        if quantity is None and not not_found:
            continue
        line = {"group_id": str(group.pk)}
        if not_found:
            line["not_found"] = True
            if quantity:
                line["quantity"] = quantity
        else:
            line["quantity"] = quantity
        replaces = post.get(prefix + "replaces", "")
        if replaces:
            line["replaces_line_id"] = replaces
        values.append(line)
    for line in lines:
        if not line.correctable:
            continue
        quantity = _whole(post.get(f"line-{line.pk}-quantity"))
        if quantity is None:
            continue
        values.append(
            {
                "location_id": str(line.location_id),
                "item_id": str(line.item_id),
                "variant_id": str(line.variant_id) if line.variant_id else None,
                "lot": line.lot,
                "expiry": line.expiry.isoformat() if line.expiry else None,
                "quantity": quantity,
                "replaces_line_id": str(line.pk),
            }
        )
    try:
        extra = int(post.get("extra_count", "0"))
    except ValueError:
        raise ValueError("invalid row count") from None
    if not 0 <= extra <= counts.MAX_LINES_PER_SAVE:
        raise ValueError("invalid row count")
    for index in range(extra):
        prefix = f"extra-{index}-"
        target = post.get(prefix + "target", "")
        quantity = _whole(post.get(prefix + "quantity"))
        if not target and quantity is None:
            continue
        item_id, variant_id = _split(target)
        values.append(
            {
                "location_id": post.get(prefix + "location") or None,
                "item_id": item_id,
                "variant_id": variant_id,
                "lot": post.get(prefix + "lot", ""),
                "expiry": post.get(prefix + "expiry", "").strip() or None,
                "quantity": quantity,
            }
        )
    return values


def _command(request, user, row, groups, lines, action):
    context = _context(user, _operation_id(request))
    if action == "record":
        values = _record_values(request, groups, lines)
        return lambda: counts.record_lines(count_id=str(row.pk), lines=values, **context)
    revision = int(request.POST.get("revision") or 0)
    if action == "reconcile":
        return lambda: reconciliation.reconcile_count(
            count_id=str(row.pk), revision=revision, **context
        )
    if action in ("adjust", "recount"):
        command = (
            reconciliation.adjust_line if action == "adjust" else reconciliation.request_recount
        )
        line_id = request.POST.get("line_id", "")
        reason = request.POST.get("reason", "")
        return lambda: command(
            count_id=str(row.pk), line_id=line_id, revision=revision, reason=reason, **context
        )
    if action == "finish":
        return lambda: counts.finish_count(count_id=str(row.pk), revision=revision, **context)
    if action == "cancel":
        reason = request.POST.get("reason", "")
        return lambda: counts.cancel_count(
            count_id=str(row.pk), revision=revision, reason=reason, **context
        )
    raise ValueError("unknown action")


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def count_detail(request, count_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    error, status = None, 200
    try:
        access = counts.Access(user)
        row = _visible(user, access, count_id)
        lines = _lines(row)
        groups, shown_lines = _sheet(user, access, row, lines)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("count unavailable (%s)", type(failure).__name__)
        return _unavailable(request, "inventory/count.html")
    if request.method == "POST":
        action = request.POST.get("action", "")
        if action in REVIEW_ACTIONS:
            # CNT-4: only a finished count is reviewed.
            if row.status != "FINISHED":
                return _forbidden(request)
        elif not (row.kind == "SESSION" and row.status == "OPEN"):
            return _forbidden(request)
        try:
            if action not in COUNT_ACTIONS | REVIEW_ACTIONS:
                raise ValueError("unknown action")
            command = _command(request, user, row, groups, shown_lines, action)
        except (CommandRefused, ValueError):
            error, status = INVALID_REQUEST, 400
        except (DatabaseError, AuthorizationUnavailable):
            return _unavailable(request, "inventory/count.html")
        else:
            error, refused, _result = _run(request, user, command, REFUSALS)
            if refused == 403:
                return _forbidden(request)
            if error is None:
                done = {
                    "finish": "finished",
                    "cancel": "cancelled",
                    "reconcile": "reconciled",
                    "adjust": "adjusted",
                    "recount": "recount",
                }
                target = reverse("inventory-count", args=[row.pk])
                return HttpResponseRedirect(f"{target}?saved={done.get(action, 'recorded')}")
            status = refused
        try:
            row = _visible(user, access, count_id)
            lines = _lines(row)
            groups, shown_lines = _sheet(user, access, row, lines)
        except (DatabaseError, AuthorizationUnavailable, ValueError):
            return _unavailable(request, "inventory/count.html")
    try:
        open_session = row.kind == "SESSION" and row.status == "OPEN"
        reviews = reconciliation.review(access, row, lines)
        review_rows = [reviews[str(line.pk)] for line in shown_lines if str(line.pk) in reviews]
        may_record = open_session and any(
            counts.may_count_at(access, pk) and counts.within(access, pk, row.location_id)
            for pk in access.active
        )
        context = {
            "title": f"{row.kind_label}: {row.title or row.scope_label}",
            "row": row,
            "groups": groups,
            "lines": shown_lines,
            "open_session": open_session,
            "may_record": may_record,
            "may_close": open_session and counts.may_manage(access, row),
            "operation_id": str(uuid.uuid4()),
            "error": error,
            "saved": request.GET.get("saved") if error is None else None,
            "review": review_rows,
            "may_reconcile": reconciliation.may_reconcile(access, row),
            "hidden_lines": row.status == "FINISHED"
            and len(counts.current_lines(lines)) != len(review_rows),
            "reconciled": bool(review_rows) and any(item.result for item in review_rows),
            "history": _history(
                access, row, {str(line.pk): line.shown_number for line in shown_lines}
            ),
        }
        if may_record:
            context["extra_rows"] = range(EXTRA_ROWS)
            context["extra_count"] = EXTRA_ROWS
            context["extra_locations"] = _countable_locations(user, access, row.location_id)
            context["extra_targets"], context["ambiguous_targets"] = _targets(user, scope=row)
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("count page unavailable")
        return _unavailable(request, "inventory/count.html")
    return render(request, "inventory/count.html", context, status=status)
