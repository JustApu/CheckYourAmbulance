"""Accountable property pages (SPEC 10.13 PROP-1 to PROP-3, CST-3, CST-5, IAZ-2; issue #611;
assigning, returning and converting an asset, PROP-5 and PROP-6, issue #613).

The property page also assigns a returnable quantity from a source location and lists the open
quantity assignments taken from locations that grant ``property`` (PROP-5, CST-2, #613 part B),
their outstanding value only with ``financial view`` at the source (CST-3).

Both pages need the ``property`` grant somewhere (at the agency root or at a location); a user
without it is refused, and the refusal is audited (section 3.4). Each page shows only the assets
whose home location grants the user ``property``; another asset reads as not found. A cost is
shown only with ``financial view`` at the asset's home location, and the outstanding value counts
only those assets (CST-3, CST-4). Writes go through cya.inventory.property, which checks every
grant again under its own lock.
"""

import logging
import uuid

from django.db import DatabaseError
from django.db.models import Q
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.core.audit_commands import CommandRefused
from cya.inventory import conditions
from cya.inventory import property as assets
from cya.inventory.catalog_views import _context, _operation_id, _run, history_offset, history_page
from cya.inventory.item_labels import ItemChoice, safe_choice_options
from cya.inventory.models import (
    CatalogItem,
    CatalogVariant,
    PropertyAsset,
    PropertyAssetEvent,
    PropertyAssignment,
    PropertyIncident,
    Recipient,
    StorageLocation,
)
from cya.routing.modules import INVENTORY, require_module
from cya.vehicle_checks.facade import vehicle_labels

logger = logging.getLogger(__name__)
PAGE_SIZE = 100
CHOICE_LIMIT = 1000
# What a property incident reports (PROP-12, #617).
INCIDENT_KIND_LABELS = {"LOSS": "Lost", "DAMAGE": "Damaged", "MALFUNCTION": "Not working"}
STATUS_LABELS = {
    "IN_SERVICE": "In service",
    "OUT_OF_SERVICE": "Out of service",
    "PERMANENTLY_ISSUED": "Permanently issued",
    "RETIRED": "Retired",
    "WRITTEN_OFF": "Written off",
}
EVENT_LABELS = {
    "CREATED": "Asset added",
    "UPDATED": "Details changed",
    "MOVED": "Physical location changed",
    "CUSTODY_CHANGED": "Custodian changed",
    "RESPONSIBILITY_CHANGED": "Responsible party changed",
    "REHOMED": "Home location changed",
    "ATTACHED": "Attached to another asset",
    "DETACHED": "Detached",
    "STATUS_CHANGED": "Status changed",
    "COST_CORRECTED": "Acquisition cost corrected",
    "CONDITION_CHANGED": "Condition recorded",
}
FIELD_LABELS = {
    "asset_tag": "Asset ID",
    "item_id": "Catalog item",
    "variant_id": "Variant",
    "serial_number": "Serial number",
    "make": "Make",
    "model_name": "Model",
    "barcode": "Barcode",
    "acquired_on": "Acquired on",
    "revision": "Revision",
}
INVALID = "The request was not valid. Reload the page and try again."
REFUSALS = {
    "INVALID_ASSET_ASSET_TAG": "Enter an asset ID of up to 64 characters.",
    "INVALID_ASSET_SERIAL_NUMBER": "Enter a serial number of up to 100 characters.",
    "INVALID_ASSET_MAKE": "Enter a make of up to 100 characters.",
    "INVALID_ASSET_MODEL_NAME": "Enter a model of up to 100 characters.",
    "INVALID_ASSET_BARCODE": "Enter a barcode of up to 128 printable characters without spaces.",
    "INVALID_ASSET_ACQUIRED_ON": "Enter the acquisition date as a date, or leave it empty.",
    "INVALID_ASSET": INVALID,
    "ACQUIRED_IN_FUTURE": "The acquisition date cannot be in the future.",
    "ASSET_TAG_EXISTS": "Another asset already has that asset ID.",
    "BARCODE_ASSIGNED": "That barcode already belongs to another asset or a catalog item.",
    "BARCODE_RESERVED": "That barcode has the form of a printed label. Use another barcode.",
    "ITEM_NOT_FOUND": "That catalog item was not found.",
    "ITEM_NOT_INDIVIDUAL": "Only an individually tracked inventory item can have assets.",
    "ITEM_INACTIVE": "That catalog item is inactive.",
    "VARIANT_NOT_FOUND": "That variant was not found.",
    "VARIANT_INACTIVE": "That variant is inactive.",
    "VARIANT_REQUIRED": "That item has variants. Choose one.",
    "HOME_LOCATION_INVALID": "Choose an active storage location for the home location.",
    "LOCATION_INVALID": "Choose an active storage location, or none.",
    "INVALID_COST": "Enter a cost of zero or more, with up to 4 decimal places, or leave it empty.",
    "REASON_REQUIRED": "Give a reason for this change.",
    "INVALID_REASON": "Give a reason of up to 2,000 characters.",
    "RECIPIENT_NOT_FOUND": "That recipient was not found.",
    "RECIPIENT_INACTIVE": "That recipient is inactive. Choose an active recipient.",
    "CUSTODIAN_REQUIRED": "A permanently issued asset must have a custodian.",
    "ASSET_CLOSED": "This asset is retired or written off and cannot be changed that way.",
    "PARENT_CLOSED": "That asset is retired or written off. Choose another.",
    "ASSET_CYCLE": "That would make the asset part of itself. Choose another asset.",
    "ASSET_NOT_FOUND": "That asset was not found.",
    "STATUS_NOT_AVAILABLE": "Choose in service or out of service.",
    "PERMANENT_ISSUE_VIA_ASSIGNMENT": (
        "A permanent issue is made, returned and converted back through the asset's assignment."
    ),
    "STALE_REVISION": "Someone else changed this asset. Reload the page and try again.",
    "NO_CHANGE": "Nothing was changed.",
    "INVALID_CONDITION": "Choose one of the active condition values.",
    "REHOME_WOULD_SHOW_COST": (
        "You have cost access at that home but not at this one, so you can't move the asset's"
        " home there."
    ),
}


class _Unavailable(Exception):
    pass


def _unavailable(request, template):
    return render(
        request,
        template,
        {
            "title": "Property unavailable",
            "error": "Property could not be loaded. Reload the page to try again.",
            "unavailable": True,
        },
        status=503,
    )


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _require(request, template):
    """The signed-in user and their access, or the response to send instead."""
    user = request.cya_user
    if user is None:
        return None, None, sign_in_redirect(request)
    try:
        access = assets.Access(user)
        allowed = access.anywhere("property")
    except (DatabaseError, AuthorizationUnavailable, ValueError) as error:
        logger.error("property access unavailable (%s)", type(error).__name__)
        return None, None, _unavailable(request, template)
    if not allowed:
        from cya.shell import navigation
        from cya.shell.views import deny_section

        return (
            None,
            None,
            deny_section(request, user, navigation.roles_for(user), "VIEW_INVENTORY_PROPERTY"),
        )
    return user, access, None


def _optional(value):
    """A posted id, or None when the field was left empty; a malformed id is a bad request."""
    value = (value or "").strip()
    return str(uuid.UUID(value)) if value else None


def _values(post):
    return {
        "asset_tag": post.get("asset_tag", ""),
        "serial_number": post.get("serial_number", ""),
        "make": post.get("make", ""),
        "model_name": post.get("model_name", ""),
        "barcode": post.get("barcode", "").strip() or None,
        "acquired_on": post.get("acquired_on", "").strip() or None,
    }


def _locations(organization_id):
    return list(
        StorageLocation.objects.filter(organization_id=organization_id, state="ACTIVE").order_by(
            "name", "id"
        )[:CHOICE_LIMIT]
    )


def _homes(access, locations, permission="property"):
    """The locations an asset may belong to where the user holds ``permission``."""
    return [
        row for row in locations if row.kind != "IN_TRANSIT" and access.allows(permission, row.pk)
    ]


def _item_choices(organization_id, tracking_mode="INDIVIDUAL"):
    """Individually tracked (or returnable) items, each with its active variants (CAT-2)."""
    items = list(
        CatalogItem.objects.filter(
            organization_id=organization_id,
            kind="INVENTORY",
            tracking_mode=tracking_mode,
            active=True,
        ).order_by("name", "id")[:CHOICE_LIMIT]
    )
    variants = {}
    for variant in CatalogVariant.objects.filter(
        organization_id=organization_id, item__in=items
    ).order_by("internal_id", "id"):
        variants.setdefault(variant.item_id, []).append(variant)
    target_choices = []
    for item in items:
        if item.pk in variants:
            target_choices.extend(
                ItemChoice(f"{item.pk}:{variant.pk}", item, variant)
                for variant in variants[item.pk]
                if variant.active
            )
        else:
            target_choices.append(ItemChoice(str(item.pk), item))
    return safe_choice_options(target_choices)


def _item_choice(value):
    """The item and variant ids of a posted choice."""
    item, _separator, variant = (value or "").partition(":")
    return str(uuid.UUID(item)), (str(uuid.UUID(variant)) if variant else None)


def _label(row):
    row.status_label = STATUS_LABELS.get(row.status, row.status)
    return row


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def property_list(request):
    template = "inventory/property.html"
    user, access, response = _require(request, template)
    if response is not None:
        return response
    error = status = None
    form = {}
    if request.method == "POST" and request.POST.get("action") == "assign_quantity":
        from cya.inventory.assignment_views import REFUSALS as ASSIGNMENT_REFUSALS

        form = request.POST
        try:
            command = _quantity_command(request, user, access)
        except CommandRefused as refusal:
            if refusal.reason_code == "ASSIGNEE_ASSET_NOT_FOUND":
                error, status = ASSIGNMENT_REFUSALS[refusal.reason_code], 409
            else:
                error, status = INVALID, 400
        except ValueError:
            error, status = INVALID, 400
        else:
            error, status, result = _run(request, user, command, ASSIGNMENT_REFUSALS)
            if status == 403:
                return _forbidden(request)
            if error is None:
                target = reverse("inventory-assignment", args=[result.body["assignment_id"]])
                return HttpResponseRedirect(target + "?saved=1")
    elif request.method == "POST":
        form = request.POST
        try:
            context = _context(user, _operation_id(request))
            item_id, variant_id = _item_choice(request.POST.get("item", ""))
            home_id = str(uuid.UUID(request.POST.get("home_location_id", "")))
            location_id = _optional(request.POST.get("location_id"))
            cost = request.POST.get("acquisition_cost", "").strip() or None
            condition_id = _optional(request.POST.get("condition_id"))
        except (CommandRefused, ValueError):
            error, status = INVALID, 400
        else:
            error, status, result = _run(
                request,
                user,
                lambda: assets.create_asset(
                    item_id=item_id,
                    variant_id=variant_id,
                    home_location_id=home_id,
                    location_id=location_id,
                    values=_values(request.POST),
                    acquisition_cost=cost,
                    condition_id=condition_id,
                    **context,
                ),
                REFUSALS,
            )
            if status == 403:
                return _forbidden(request)
            if error is None:
                target = reverse("inventory-property-asset", args=[result.body["asset_id"]])
                return HttpResponseRedirect(target + "?saved=1")
    if request.method != "POST":
        # An entitlement's suggestion fills in the quantity form; nothing is issued until it is
        # sent (PROP-13, issue #618).
        form = {
            "item": request.GET.get("item", ""),
            "source_location_id": request.GET.get("source", ""),
            "quantity": request.GET.get("quantity", ""),
            "recipient_id": request.GET.get("recipient", ""),
        }
        open_form = "quantity" if form["item"] or form["recipient_id"] else ""
    else:
        open_form = "quantity" if form.get("action") == "assign_quantity" else "asset"
    query = request.GET.get("q", "").strip()[:100]
    show_closed = request.GET.get("closed") == "1"
    try:
        offset = min(max(0, int(request.GET.get("offset", "0"))), 1000000)
    except ValueError:
        offset = 0
    try:
        rows = assets.visible_assets(user, access)
        if not show_closed:
            rows = rows.exclude(status__in=assets.CLOSED_STATUSES)
        if query:
            rows = rows.filter(
                Q(asset_tag__icontains=query)
                | Q(serial_number__icontains=query)
                | Q(make__icontains=query)
                | Q(model_name__icontains=query)
                # The barcode column is ASCII; a non-ASCII query would not compare.
                | (Q(barcode=query) if assets.CODE.match(query) else Q(pk__in=[]))
                | Q(item__name__icontains=query)
            )
        rows = [
            _label(row)
            for row in rows.select_related(
                "item", "variant", "home_location", "location", "custodian"
            ).order_by("asset_tag", "id")[offset : offset + PAGE_SIZE + 1]
        ]
        total = assets.outstanding(user, access)
        locations = _locations(user.organization_id)
        homes = _homes(access, locations)
        cost_homes = {str(row.pk) for row in _homes(access, locations, "financial_manage")}
        items, ambiguous_choices = _item_choices(user.organization_id)
        condition_choices = conditions.active_conditions(user.organization_id)
        quantities = _quantity_context(user, access, locations)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("property list unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    return render(
        request,
        template,
        {
            "title": "Property",
            "assets": rows[:PAGE_SIZE],
            "more": len(rows) > PAGE_SIZE,
            "offset": offset,
            "next_offset": offset + PAGE_SIZE,
            "previous_offset": max(0, offset - PAGE_SIZE),
            "query": query,
            "show_closed": show_closed,
            "total": total,
            "error": error,
            "form": form,
            "items": items,
            "open_form": open_form,
            "ambiguous_choices": ambiguous_choices,
            "homes": homes,
            "locations": locations,
            "may_enter_cost": bool(cost_homes),
            "conditions": condition_choices,
            **quantities,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )


def _recorded(event, names, show_cost):
    """What an event recorded, in readable words; the cost only with financial view (CST-3)."""
    shown = [
        ("Status", STATUS_LABELS.get(event.status, event.status)),
        ("Home location", names.get(str(event.home_location_id), "(a location)")),
        ("Physical location", _place_name(event, names)),
        ("Custodian", _name(names, event.custodian_id)),
        ("Responsible party", _name(names, event.responsible_id)),
        ("Attached to", _name(names, event.parent_id)),
        ("Condition", _condition_name(names, event)),
    ]
    if show_cost:
        cost = event.acquisition_cost
        shown.append(("Acquisition cost", "Unknown" if cost is None else f"{cost:.4f}"))
    snapshot = event.snapshot if isinstance(event.snapshot, dict) else {}
    for key, value in snapshot.items():
        if key in {"item_id", "variant_id"}:
            continue
        shown.append(
            (
                FIELD_LABELS.get(key, key.replace("_", " ").capitalize()),
                "(none)" if value in (None, "") else str(value),
            )
        )
    # A cost correction's reason is about the cost, so it is shown only with the cost (CST-3).
    if event.reason and (show_cost or event.event_type != "COST_CORRECTED"):
        shown.append(("Reason", event.reason))
    return shown


def _place_name(event, names):
    if event.place_kind == "VEHICLE":
        return names.get(("vehicle", str(event.place_vehicle_id)), "(vehicle not shown)")
    if event.place_kind == "NAMED":
        return event.place_name or "(none)"
    if event.place_kind == "UNKNOWN":
        return "Not recorded"
    return _name(names, event.location_id)


def _condition_name(names, event):
    # The value's name when the event was recorded (PROP-12), keyed as conditions.names_at keys it.
    if event.condition_id is None:
        return "(none)"
    return names.get((str(event.condition_id), event.recorded_at), "(not shown)")


def _name(names, pk):
    if pk is None:
        return "(none)"
    return names.get(str(pk), "(not shown)")


def _names(organization_id, events, access):
    """Names for the locations, recipients and assets the events refer to."""
    locations, recipients, parents, vehicles, values = set(), set(), set(), set(), set()
    for event in events:
        if event.condition_id:
            values.add((event.condition_id, event.recorded_at))
        locations.update(pk for pk in (event.home_location_id, event.location_id) if pk)
        recipients.update(pk for pk in (event.custodian_id, event.responsible_id) if pk)
        if event.place_vehicle_id:
            vehicles.add(event.place_vehicle_id)
        if event.parent_id:
            parents.add(event.parent_id)
    names = {
        str(pk): name
        for pk, name in StorageLocation.objects.filter(
            organization_id=organization_id, pk__in=locations
        ).values_list("pk", "name")
    }
    names.update(
        (str(pk), name)
        for pk, name in Recipient.objects.filter(
            organization_id=organization_id, pk__in=recipients
        ).values_list("pk", "name")
    )
    # A condition value is an agency setting, so its name is shown to anyone who sees the asset,
    # as it was named when each event was recorded (PROP-12).
    names.update(conditions.names_at(organization_id, values))
    names.update(
        (("vehicle", str(pk)), label)
        for pk, label in vehicle_labels(organization_id, vehicles).items()
    )
    names.update(
        (str(pk), tag)
        for pk, tag, home in PropertyAsset.objects.filter(
            organization_id=organization_id,
            pk__in=parents,
            item__isnull=False,
            home_location__isnull=False,
        ).values_list("pk", "asset_tag", "home_location_id")
        if access.allows("property", home)
    )
    return names


def _assignment_context(user, access, row):
    """The asset's open assignment and the choices of the assign form (PROP-5, PROP-6, #613)."""
    from cya.inventory import assignment as assignments
    from cya.inventory.assignment_views import KIND_LABELS, describe, terms
    from cya.inventory.withdrawals import vehicles_offered

    org_id = user.organization_id
    current = assignments.open_assignment(org_id, row.pk)
    assignee = None
    if current is not None:
        terms(current, assignments.latest_event(current))
        names = {}
        if current.target_asset_id:
            target = PropertyAsset.objects.filter(
                pk=current.target_asset_id,
                item__isnull=False,
                home_location__isnull=False,
            ).first()
            if target is not None and access.allows("property", target.home_location_id):
                names[str(target.pk)] = target.asset_tag
        vehicles = vehicle_labels(org_id, [current.vehicle_id])
        assignee = describe(current, names, vehicles)
    offered = vehicles_offered(org_id)
    vehicles = []
    if offered and current is None:
        from cya.vehicle_checks.facade import vehicle_options

        vehicles = vehicle_options(org_id, active_only=True, limit=CHOICE_LIMIT)
    policy = assignments.policy_for(org_id, row.item)
    if policy is None:
        policy_text = "This item has no default return policy: choose the kind of assignment."
    elif policy[0] == "DAYS":
        policy_text = f"The default is a return within {policy[1]} days."
    elif policy[0] == "INDEFINITE":
        policy_text = "The default is an indefinite assignment, returnable with no due date."
    else:
        policy_text = "The default is never returned: a permanent issue to a person."
    return {
        "open_assignment": current,
        "open_assignee": assignee,
        "vehicles_offered": offered,
        "vehicles": vehicles,
        "policy_text": policy_text,
        "assignment_kinds": list(KIND_LABELS.items()),
    }


def _asset_command(request, user, access, row):
    """The command a detail form posted, or raise ValueError/CommandRefused for a bad request."""
    action = request.POST.get("action", "")
    revision = int(request.POST.get("revision", ""))
    context = _context(user, _operation_id(request))
    common = {"asset_id": str(row.pk), "revision": revision, **context}
    post = request.POST
    if action == "update":
        values = _values(post)
        return lambda: assets.update_asset(values=values, **common)
    if action == "move":
        location_id = _optional(post.get("location_id"))
        place_kind = post.get("place_kind", "STORAGE")
        vehicle_id = _optional(post.get("vehicle_id"))
        place_name = post.get("place_name", "")
        note = post.get("note", "")
        if place_kind == "NAMED":
            location_id = None
            vehicle_id = None
        elif place_kind == "VEHICLE":
            location_id = None
            place_name = None
        elif place_kind == "UNKNOWN":
            location_id = None
            vehicle_id = None
            place_name = None
        elif place_kind == "STORAGE":
            vehicle_id = None
            place_name = None
        condition_id = _optional(post.get("condition_id"))
        return lambda: assets.move_asset(
            location_id=location_id,
            place_kind=place_kind,
            vehicle_id=vehicle_id,
            place_name=place_name,
            note=note,
            condition_id=condition_id,
            **common,
        )
    if action == "condition":
        condition_id = _optional(post.get("condition_id"))
        return lambda: assets.set_condition(condition_id=condition_id, **common)
    if action in {"custodian", "responsible"}:
        recipient_id = _optional(post.get("recipient_id"))
        command = assets.set_custodian if action == "custodian" else assets.set_responsible
        return lambda: command(recipient_id=recipient_id, **common)
    if action == "rehome":
        home_id = str(uuid.UUID(post.get("home_location_id", "")))
        return lambda: assets.rehome_asset(home_location_id=home_id, **common)
    if action == "attach":
        tag = " ".join(post.get("parent_tag", "").split())
        if not tag or len(tag) > 64:
            raise CommandRefused("ASSET_NOT_FOUND")
        parent = (
            PropertyAsset.objects.filter(
                organization_id=user.organization_id,
                asset_tag=tag,
                item__isnull=False,
                home_location__isnull=False,
            )
            .values_list("pk", "home_location_id")
            .first()
        )
        # An asset the user may not see reads as not found, as on its own page (IAZ-5).
        if parent is None or not access.allows("property", parent[1]):
            raise CommandRefused("ASSET_NOT_FOUND")
        return lambda: assets.attach_asset(parent_id=str(parent[0]), **common)
    if action == "detach":
        return lambda: assets.attach_asset(parent_id=None, **common)
    if action == "status":
        status = post.get("status", "")
        reason = post.get("reason", "")
        return lambda: assets.set_status(status=status, reason=reason, **common)
    if action == "cost":
        cost = post.get("acquisition_cost", "").strip() or None
        reason = post.get("reason", "")
        return lambda: assets.correct_cost(acquisition_cost=cost, reason=reason, **common)
    if action == "assign":
        return _assign_command(post, user, access, common)
    if action in {"return", "convert"}:
        # The asset's open assignment, named by the form (PROP-5, #613).
        from cya.inventory.assignment_views import assignment_command

        assignment_id = str(uuid.UUID(post.get("assignment_id", "")))
        if not PropertyAssignment.objects.filter(
            organization_id=user.organization_id, pk=assignment_id, asset=row
        ).exists():
            raise CommandRefused("ASSIGNMENT_NOT_FOUND")
        return assignment_command(post, context, assignment_id)
    raise ValueError("unknown action")


def _quantity_context(user, access, locations):
    """The quantity assign form's choices and the open quantity assignments taken from locations
    that grant ``property`` (PROP-5, IAZ-5), with their value only where financial view allows
    (CST-3)."""
    from cya.inventory import assignment as assignments
    from cya.inventory.assignment_views import KIND_LABELS, describe, terms, with_value
    from cya.inventory.withdrawals import vehicles_offered

    org_id = user.organization_id
    rows = list(
        assignments.quantity_assignments(user, access).order_by("item__name", "id")[:PAGE_SIZE]
    )
    vehicle_names = vehicle_labels(org_id, [row.vehicle_id for row in rows])
    cache = {}
    for row in rows:
        with_value(terms(row, assignments.latest_event(row)), access, cache)
        row.assignee_text = describe(row, vehicle_names=vehicle_names)
    offered = vehicles_offered(org_id)
    vehicles = []
    if offered:
        from cya.vehicle_checks.facade import vehicle_options

        vehicles = vehicle_options(org_id, active_only=True, limit=CHOICE_LIMIT)
    returnable_items, ambiguous_returnable = _item_choices(org_id, "RETURNABLE")
    return {
        "quantity_assignments": rows,
        "returnable_items": returnable_items,
        "ambiguous_returnable_items": ambiguous_returnable,
        "sources": _homes(access, locations),
        "recipients": list(
            Recipient.objects.filter(organization_id=org_id, active=True).order_by("name", "id")[
                :CHOICE_LIMIT
            ]
        ),
        "vehicles_offered": offered,
        "vehicles": vehicles,
        "assignment_kinds": list(KIND_LABELS.items()),
    }


def _quantity_command(request, user, access):
    """The quantity assign command of the property page's form (PROP-5, CST-2, #613 part B)."""
    from cya.inventory import assignment as assignments

    post = request.POST
    context = _context(user, _operation_id(request))
    item_id, variant_id = _item_choice(post.get("item", ""))
    source = str(uuid.UUID(post.get("source_location_id", "")))
    quantity = int(post.get("quantity", ""))
    values = _assignee_values(post, user, access)
    return lambda: assignments.assign(
        item_id=item_id,
        variant_id=variant_id,
        quantity=quantity,
        location_id=source,
        **values,
        **context,
    )


def _assignee_values(post, user, access):
    """The assignee and terms an assign form posted (PROP-5, #613)."""
    kind_of_assignee = post.get("assignee_kind", "")
    assignee_id, vehicle_text = None, ""
    if kind_of_assignee == "RECIPIENT":
        assignee_id = _optional(post.get("recipient_id"))
    elif kind_of_assignee == "VEHICLE":
        assignee_id = _optional(post.get("vehicle_id"))
        vehicle_text = post.get("vehicle_text", "")
    elif kind_of_assignee == "LOCATION":
        assignee_id = _optional(post.get("location_id"))
    elif kind_of_assignee == "ASSET":
        tag = " ".join(post.get("target_tag", "").split())
        if not tag or len(tag) > 64:
            raise CommandRefused("ASSIGNEE_ASSET_NOT_FOUND")
        target = (
            PropertyAsset.objects.filter(
                organization_id=user.organization_id,
                asset_tag=tag,
                item__isnull=False,
                home_location__isnull=False,
            )
            .values_list("pk", "home_location_id")
            .first()
        )
        # An asset the user may not see reads as not found, as on its own page (IAZ-5).
        if target is None or not access.allows("property", target[1]):
            raise CommandRefused("ASSIGNEE_ASSET_NOT_FOUND")
        assignee_id = str(target[0])
    return {
        "assignee_kind": kind_of_assignee,
        "assignee_id": assignee_id,
        "vehicle_text": vehicle_text,
        "kind": post.get("kind", "") or None,
        "expected_return_on": post.get("expected_return_on", "").strip() or None,
        "override_reason": post.get("override_reason", ""),
    }


def _assign_command(post, user, access, common):
    """The assign command of the asset page's form (PROP-5, #613)."""
    from cya.inventory import assignment as assignments

    values = _assignee_values(post, user, access)
    # The condition at issue (PROP-12, #617), one of the agency's active values, or none.
    condition_id = _optional(post.get("condition_id"))
    return lambda: assignments.assign(**values, condition_id=condition_id, **common)


@never_cache
@require_module(INVENTORY)
@require_http_methods(["GET", "HEAD", "POST"])
def property_detail(request, asset_id):
    template = "inventory/property_asset.html"
    user, access, response = _require(request, template)
    if response is not None:
        return response
    try:
        uuid.UUID(asset_id)
        row = (
            PropertyAsset.objects.select_related(
                "item",
                "variant",
                "home_location",
                "location",
                "custodian",
                "responsible",
                "parent",
                "condition",
            )
            .filter(
                organization_id=user.organization_id,
                pk=asset_id,
                item__isnull=False,
                home_location__isnull=False,
            )
            .first()
        )
        # An asset whose home location does not grant property reads as not found (IAZ-5).
        if row is not None and not access.allows("property", row.home_location_id):
            row = None
    except ValueError:
        row = None
    except (DatabaseError, AuthorizationUnavailable):
        logger.error("property asset unavailable")
        return _unavailable(request, template)
    if row is None:
        raise Http404
    error = status = None
    if request.method == "POST":
        from cya.inventory.assignment_views import REFUSALS as ASSIGNMENT_REFUSALS

        refusals = {**ASSIGNMENT_REFUSALS, **REFUSALS}
        try:
            command = _asset_command(request, user, access, row)
        except CommandRefused as refusal:
            if refusal.reason_code in {
                "ASSET_NOT_FOUND",
                "ASSIGNEE_ASSET_NOT_FOUND",
                "ASSIGNMENT_NOT_FOUND",
            }:
                error, status = refusals[refusal.reason_code], 409
            else:
                error, status = INVALID, 400
        except ValueError:
            error, status = INVALID, 400
        except DatabaseError:
            logger.error("property asset unavailable")
            return _unavailable(request, template)
        else:
            error, status, _result = _run(request, user, command, refusals)
            if status == 403:
                return _forbidden(request)
            if error is None:
                return HttpResponseRedirect(
                    reverse("inventory-property-asset", args=[row.pk]) + "?saved=1"
                )
    try:
        if request.method == "POST":
            row.refresh_from_db()
        show_cost = assets.may_view_cost(access, row)
        may_correct_cost = access.allows("financial_manage", row.home_location_id)
        events, history = history_page(
            PropertyAssetEvent.objects.filter(organization_id=user.organization_id, asset=row)
            .select_related("actor_user")
            .order_by("-sequence"),
            history_offset(request),
        )
        names = _names(user.organization_id, events, access)
        locations = _locations(user.organization_id)
        from cya.vehicle_checks.facade import vehicle_options

        vehicles = vehicle_options(user.organization_id, active_only=True, limit=CHOICE_LIMIT)
        named_places = list(
            PropertyAsset.objects.filter(
                organization_id=user.organization_id, place_kind="NAMED"
            )
            .exclude(place_name="")
            .order_by("place_name", "id")
            .values_list("place_name", flat=True)
            .distinct()[:CHOICE_LIMIT]
        )
        homes = _homes(access, locations)
        recipients = list(
            Recipient.objects.filter(organization_id=user.organization_id, active=True).order_by(
                "name", "id"
            )[:CHOICE_LIMIT]
        )
        # The current holders stay choosable, so an inactive one is not shown as "No one".
        holders = {row.custodian_id, row.responsible_id} - {None} - {r.pk for r in recipients}
        recipients += list(
            Recipient.objects.filter(organization_id=user.organization_id, pk__in=holders)
        )
        attached = [
            _label(child)
            for child in assets.visible_assets(user, access)
            .filter(parent=row)
            .order_by("asset_tag", "id")[:PAGE_SIZE]
        ]
        parent_visible = row.parent is not None and access.allows(
            "property", row.parent.home_location_id
        )
        assigning = _assignment_context(user, access, row)
        condition_choices = conditions.active_conditions(user.organization_id)
        # Its incidents (PROP-12, #617): readable here, as the asset is.
        incident_rows = list(
            PropertyIncident.objects.filter(organization_id=user.organization_id, asset=row)
            .select_related("reported_by")
            .order_by("status", "-reported_at", "-id")[:PAGE_SIZE]
        )
        # Its audit findings (PROP-10, #616): readable here, as the asset is; the audit itself is
        # linked only where the viewer has property at the audit's scope (IAZ-5).
        from cya.inventory import property_audits
        from cya.inventory.models import PropertyAuditFinding

        audit_findings = list(
            PropertyAuditFinding.objects.filter(organization_id=user.organization_id, asset=row)
            .select_related("audit")
            .order_by("-recorded_at", "-id")[:PAGE_SIZE]
        )
        audit_access = property_audits.Access(user)
        for finding in audit_findings:
            finding.kind_label = property_audits.KIND_LABELS[finding.kind]
            finding.audit_visible = property_audits.may_view(audit_access, finding.audit)
    except (DatabaseError, AuthorizationUnavailable, ValueError) as failure:
        logger.error("property asset unavailable (%s)", type(failure).__name__)
        return _unavailable(request, template)
    for event in events:
        event.label = EVENT_LABELS.get(event.event_type, event.event_type)
        event.values = _recorded(event, names, show_cost)
    for incident in incident_rows:
        incident.kind_label = INCIDENT_KIND_LABELS.get(incident.kind, incident.kind)
    return render(
        request,
        template,
        {
            "title": row.asset_tag,
            "asset": _label(row),
            "closed": row.status in assets.CLOSED_STATUSES,
            "show_cost": show_cost,
            "may_correct_cost": may_correct_cost,
            "parent_visible": parent_visible,
            "attached": attached,
            "events": events,
            **history,
            "locations": locations,
            "vehicles": vehicles,
            "named_places": named_places,
            "current_place": (
                row.location.name
                if row.place_kind == "STORAGE" and row.location_id
                else vehicle_labels(user.organization_id, [row.place_vehicle_id]).get(
                    str(row.place_vehicle_id), "(vehicle not shown)"
                )
                if row.place_kind == "VEHICLE"
                else row.place_name
                if row.place_kind == "NAMED"
                else "Not recorded"
            ),
            "homes": homes,
            "recipients": recipients,
            # A permanent issue is made through an assignment (PROP-6, #613).
            "statuses": [
                (key, STATUS_LABELS[key])
                for key in assets.SETTABLE_STATUSES
                if key != "PERMANENTLY_ISSUED"
            ],
            "permanently_issued": row.status == "PERMANENTLY_ISSUED",
            "conditions": condition_choices,
            "incidents": incident_rows,
            "audit_findings": audit_findings,
            **assigning,
            "error": error,
            "operation_id": str(uuid.uuid4()),
        },
        status=status or 200,
    )
