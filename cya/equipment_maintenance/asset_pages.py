"""Equipment asset work pages (SPEC 19.0.0 §11.7, issue #811)."""

import logging
import uuid
from datetime import UTC, timedelta

from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict
from cya.equipment_maintenance import schedules
from cya.equipment_maintenance.asset_list import listing
from cya.equipment_maintenance.asset_states import StatesUnavailable
from cya.equipment_maintenance.models import EquipmentChecklistOpen
from cya.maintenance import asset_problems, asset_status, assets
from cya.maintenance.access import user_groups
from cya.maintenance.check_gate import equipment_checks_open
from cya.maintenance.check_policy import check_access
from cya.maintenance.rule_pages import module_nav
from cya.routing.modules import EQUIPMENT_MAINTENANCE
from cya.shell import navigation
from cya.shell.views import deny_section
from cya.vehicle_checks.facade import asset_due_times

logger = logging.getLogger(__name__)
PAGE_SIZE = 50
EXEMPT_DAYS = 31  # one period of exempt due times; a schedule has at most one due time a day
HISTORY_SIZE = 20
INVALID = "The change could not be confirmed. Reload the page before trying again."
REFUSALS = {
    "ASSET_TAG_EXISTS": "Another asset already has that asset ID.",
    "ASSET_NOT_FOUND": "That asset was not found.",
    "ASSET_IN_INVENTORY": "Manage this asset in Inventory while Inventory is enabled.",
    "ASSET_CLOSED": "Retired or written-off assets cannot be changed this way.",
    "ASSET_PERMANENTLY_ISSUED": "A permanently issued asset does not change its status here.",
    "ASSET_NOT_RETIRED": "That asset is not retired.",
    "ASSET_RESTORE_UNAVAILABLE": "This asset does not have a restorable prior status.",
    "DUPLICATE_SERIAL_CONFIRMATION_REQUIRED": "Confirm that this serial number is already in use.",
    "INVALID_ASSET": "Enter valid asset details.",
    "INVALID_ASSET_ASSET_TAG": "Enter an asset ID of up to 64 characters.",
    "INVALID_ASSET_NAME": "Enter a name of up to 200 characters.",
    "INVALID_ASSET_CATEGORY": "Enter a category of up to 100 characters.",
    "INVALID_ASSET_PLACE": "Enter a named place of up to 200 characters.",
    "INVALID_ASSET_SERIAL_NUMBER": "Enter a serial number of up to 100 characters.",
    "INVALID_ASSET_MAKE": "Enter a make of up to 100 characters.",
    "INVALID_ASSET_MODEL_NAME": "Enter a model of up to 100 characters.",
    "INVALID_CONFIRMATION": "The duplicate confirmation was not valid.",
    "INVALID_REASON": "Enter a reason of up to 2,000 characters.",
    "REASON_REQUIRED": "Give a reason for the change.",
    "INVALID_PLACE": "Choose a valid place for the asset.",
    "LOCATION_INVALID": "Choose a storage location available to you.",
    "VEHICLE_NOT_FOUND": "Choose an active vehicle in this agency.",
    "VEHICLE_INACTIVE": "Choose an active vehicle in this agency.",
    "STORAGE_PLACE_REQUIRES_INVENTORY": (
        "Storage locations are available when Inventory is enabled."
    ),
    "NO_CHANGE": "Nothing was changed.",
    "STALE_REVISION": "Someone else changed this asset. Reload the page and try again.",
    "HOME_LOCATION_INVALID": "Choose an active Inventory home where you have property access.",
    "ITEM_NOT_FOUND": "Choose an active individually tracked Inventory item.",
    "ITEM_NOT_INDIVIDUAL": "Choose an active individually tracked Inventory item.",
    "ITEM_INACTIVE": "Choose an active individually tracked Inventory item.",
    "VARIANT_NOT_FOUND": "Choose an active variant for this item.",
    "VARIANT_INACTIVE": "Choose an active variant for this item.",
    "VARIANT_REQUIRED": "Choose a variant for this item.",
    "INVALID_CONDITION": "Choose an active condition.",
    "ASSET_ALREADY_IN_INVENTORY": "This asset is already in Inventory.",
    "ALREADY_IN_INVENTORY": "This asset is already in Inventory.",
}
STATUS_LABELS = {
    "IN_SERVICE": "In service",
    "OUT_OF_SERVICE": "Out of service",
    "PERMANENTLY_ISSUED": "Permanently issued",
    "RETIRED": "Retired",
    "WRITTEN_OFF": "Written off",
}


def _open(request, group="view"):
    user = request.cya_user
    if user is None:
        return None, None, sign_in_redirect(request)
    groups = user_groups(user, EQUIPMENT_MAINTENANCE)
    if group not in groups:
        return (
            None,
            None,
            deny_section(
                request, user, navigation.roles_for(user), f"{group}_EQUIPMENT_MAINTENANCE".upper()
            ),
        )
    return user, groups, None


def _run(request, user, command, **values):
    operation_id = admin_pages.operation_id_from(request)
    if operation_id is None:
        return None, (400, "Reload the page and try again.")
    context = {**admin_pages.context_ids(user), "operation_id": operation_id}
    try:
        result = command(**values, **context)
    except CommandDenied:
        return None, (403, "Not permitted.")
    except CommandRefused as refusal:
        return None, (
            409 if refusal.reason_code in {"STALE_REVISION", "NO_CHANGE"} else 400,
            REFUSALS.get(refusal.reason_code, "The request was not valid."),
        )
    except (OperationConflict, ValueError):
        return None, (409, "Reload the page and try again.")
    except admin_pages.UNAVAILABLE as error:
        logger.error("equipment asset change unavailable (%s)", type(error).__name__)
        return None, (503, INVALID)
    if result.operation_reused:
        return None, (409, "Reload the page and try again.")
    return result.body, None


def _optional_uuid(value):
    value = (value or "").strip()
    return str(uuid.UUID(value)) if value else None


def _posted_place(post):
    """The place of the chosen kind. The form sends every place field, the old place's too."""
    kind = post.get("place_kind", "")
    return {
        "place_kind": kind,
        "location_id": _optional_uuid(post.get("location_id")) if kind == "STORAGE" else None,
        "vehicle_id": _optional_uuid(post.get("vehicle_id")) if kind == "VEHICLE" else None,
        "place_name": (post.get("place_name", "").strip() or None) if kind == "NAMED" else None,
    }


def _revision(request):
    raw = request.POST.get("revision", "")
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) < 10 else -1


def _page(request, template, context, *, status=200):
    from cya.core.admin_pages import new_operation_id

    groups = context.pop("groups", ())
    operation_ids = {
        name: new_operation_id()
        for name in ("update", "move", "set_status", "retire", "restore", "add_to_inventory")
    }
    return render(
        request,
        f"equipment_maintenance/{template}.html",
        {
            "title": context.get("title", "Equipment assets"),
            "saved": request.method == "GET" and request.GET.get("saved") == "1",
            "operation_id": new_operation_id(),
            "operation_ids": operation_ids,
            "can_manage_equipment": "manage_equipment" in groups,
            "show_checklist_setup": equipment_checks_open() and "manage_checks" in groups,
            # The rule of the page itself (schedule_pages).
            "show_check_schedule": template == "asset_detail"
            and check_access(request.cya_user).may("see_equipment_checks"),
            "cya_module_nav": module_nav(
                EQUIPMENT_MAINTENANCE, groups, "assets", top=template == "asset_list"
            ),
            **context,
        },
        status=status,
    )


@never_cache
@require_http_methods(["GET", "HEAD"])
def asset_list(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    # Someone who may only check equipment finds here what to check (EQC-16).
    show_checks = check_access(user).may("see_equipment_checks")
    if show_checks:
        groups = user_groups(user, EQUIPMENT_MAINTENANCE)
    else:
        user, groups, response = _open(request)
        if response:
            return response
    try:
        offset = min(max(0, int(request.GET.get("offset", "0"))), 1_000_000)
    except ValueError:
        offset = 0
    unavailable = False
    if show_checks:
        try:
            context = listing(user, request.GET, timezone.now(), offset=offset, size=PAGE_SIZE)
        except StatesUnavailable:
            logger.exception("equipment list without the state of the checks")
            show_checks, unavailable = False, True
    if not show_checks:
        records = assets.asset_options(user, active_only=False, limit=PAGE_SIZE + 1, offset=offset)
        context = {
            "rows": [{"record": record} for record in records[:PAGE_SIZE]],
            "any_asset": bool(records),
            "offset": offset,
            "previous_offset": max(0, offset - PAGE_SIZE),
            "next_offset": offset + PAGE_SIZE if len(records) > PAGE_SIZE else None,
        }
    custody = {}
    if "view" in groups:
        custody = assets.custody_contexts(user, [row["record"].id for row in context["rows"]])
    for row in context["rows"]:
        row["custody"] = custody.get(row["record"].id)
        row["status_label"] = STATUS_LABELS.get(row["record"].status, row["record"].status)
    return _page(
        request,
        "asset_list",
        {
            **context,
            "title": "Equipment assets",
            "show_checks": show_checks,
            "checks_unavailable": unavailable,
            "has_custody": bool(custody),
            "groups": groups,
        },
    )


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def asset_new(request):
    user, groups, response = _open(request, "manage_equipment")
    if response:
        return response
    error = None
    if request.method == "POST":
        values = {
            key: request.POST.get(key, "")
            for key in ("asset_tag", "name", "category", "serial_number", "make", "model_name")
        }
        body, failure = _run(
            request,
            user,
            assets.create_equipment_asset,
            values=values,
            confirm_duplicate=request.POST.get("confirm_duplicate") == "yes",
        )
        if failure is None:
            return HttpResponseRedirect(
                reverse("equipment-asset", args=[body["asset_id"]]) + "?saved=1"
            )
        status, error = failure
        if status == 403:
            return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    return _page(
        request,
        "asset_form",
        {
            "title": "Add equipment asset",
            "new": True,
            "form": request.POST if request.method == "POST" else {},
            "error": error,
            "groups": groups,
        },
        status=(status if request.method == "POST" and error else 200),
    )


def _instant(text):
    """A time with its zone from a link of the page, in UTC, or None."""
    try:
        found = parse_datetime(text)
        return found.astimezone(UTC) if found and timezone.is_aware(found) else None
    except (ValueError, OverflowError):
        return None


def _exempt(organization_id, asset_id, now, query):
    """One period of exempt due times and the end of the one before it, or None if there is none.

    Every exempt due time is in one of the periods (EQC-12), and each is short (NFR-6). A period ends
    in or at the end of a time in which the asset was out of service, so the time between those,
    however long, is passed over. The first one shows the newest.
    """
    asked = _instant(query.get("exempt", ""))
    end = asset_status.paused_until(organization_id, asset_id, min(asked, now) if asked else now)
    if end is None:
        return None
    start = end - timedelta(days=EXEMPT_DAYS)
    found = [
        {
            "due_at": due.due_at,
            "text": due.states[due.exempt[0]].display_text,
            "items": len(due.exempt),
        }
        for due in reversed(asset_due_times(organization_id, asset_id, now, since=start, until=end))
        if due.exempt and due.due_at > start
    ]
    earlier = asset_status.paused_until(organization_id, asset_id, start)
    if not (found or earlier or asked):
        return None
    return {
        "rows": found,
        "start": start,
        "end": end,
        "earlier": earlier and earlier.isoformat(),
        "asked": asked is not None,
    }


def _service(user, record, managed_in_inventory, query):
    """Whether the asset is in service, and what that does to its checks (EQC-12 to EQC-14).

    ``query``: that of the request, which says how far back the two lists of the past go.
    """
    access = check_access(user)
    if not access.may("see_equipment_checks"):
        return None
    organization_id, now = str(user.organization_id), timezone.now()
    opened = EquipmentChecklistOpen.objects.filter(
        organization_id=organization_id, asset_id=record.id
    ).first()
    upcoming = []
    if opened is not None and record.active:
        rows = schedules.revisions(organization_id, opened.checklist_id)
        upcoming = schedules.next_due_times(rows, now, 1)
    exempt = _exempt(organization_id, record.id, now, query)
    try:
        offset = int(query.get("history", "0"))
    except ValueError:
        offset = 0
    offset, total, changes = assets.status_page(
        organization_id, record.id, offset=offset, limit=HISTORY_SIZE
    )
    older = offset + HISTORY_SIZE

    def link(**values):
        """A link to this page with another part of one list; the rest of the query stays."""
        found = query.copy()
        found.pop("saved", None)
        for name, value in values.items():
            found.pop(name, None)
            if value:
                found[name] = value
        return "?" + found.urlencode()

    if exempt:
        exempt["earlier_link"] = exempt["earlier"] and link(exempt=exempt["earlier"])
        exempt["latest_link"] = exempt["asked"] and link(exempt=None)
    changeable = record.status in ("IN_SERVICE", "OUT_OF_SERVICE") and not managed_in_inventory
    return {
        "history": [
            {**change._asdict(), "label": STATUS_LABELS[change.status]} for change in changes
        ],
        "first_number": offset + 1,
        "older_link": older < total and link(history=older),
        "newer_link": offset > 0 and link(history=max(0, offset - HISTORY_SIZE)),
        "paused": record.status in asset_status.PAUSED,
        "next": upcoming[0] if upcoming else None,
        "exempt": exempt,
        "may_change": changeable and access.may("set_equipment_service_status"),
        "target": "IN_SERVICE" if record.status == "OUT_OF_SERVICE" else "OUT_OF_SERVICE",
    }


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def asset_detail(request, asset_id):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    groups = user_groups(user, EQUIPMENT_MAINTENANCE)
    check_only = "view" not in groups and check_access(user).may("see_equipment_checks")
    if "view" not in groups and not check_only:
        return deny_section(request, user, navigation.roles_for(user), "VIEW_EQUIPMENT_MAINTENANCE")
    try:
        asset_id = str(uuid.UUID(asset_id))
    except ValueError:
        raise Http404 from None
    record = assets.asset_contexts(user, [asset_id]).get(asset_id)
    if record is None:
        raise Http404
    if check_only:
        error, status = None, 200
        if request.method == "POST":
            if (
                request.POST.get("action") != "set_status"
                or not equipment_checks_open()
                or not check_access(user).may("set_equipment_service_status")
            ):
                return deny_section(
                    request,
                    user,
                    navigation.roles_for(user),
                    "SET_EQUIPMENT_SERVICE_STATUS_EQUIPMENT_MAINTENANCE",
                )
            body, failure = _run(
                request,
                user,
                assets.set_equipment_asset_status,
                asset_id=asset_id,
                revision=_revision(request),
                status=request.POST.get("status", ""),
                reason=request.POST.get("reason", ""),
            )
            if failure is None:
                return HttpResponseRedirect(
                    reverse("equipment-asset", args=[asset_id]) + "?saved=1"
                )
            status, error = failure
            if status == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
        inventory_options = assets.inventory_add_options(user)
        return _page(
            request,
            "asset_check_only",
            {
                "title": record.name,
                "record": record,
                "status_label": STATUS_LABELS.get(record.status, record.status),
                "show_checking": check_access(user).may("open_join_inspection_session"),
                "show_check_schedule": check_access(user).may("see_equipment_checks"),
                "service": _service(
                    user,
                    record,
                    record.in_inventory and inventory_options["enabled"],
                    request.GET,
                ),
                "inventory_options": inventory_options,
                "form": {
                    "action": "set_status" if request.method == "POST" else "",
                    "reason": request.POST.get("reason", "") if request.method == "POST" else "",
                },
                "error": error,
                "groups": groups,
            },
            status=status,
        )
    error = None
    if request.method == "POST":
        action = request.POST.get("action", "")
        revision = _revision(request)
        if action == "update":
            values = {
                key: request.POST.get(key, "")
                for key in (
                    "asset_tag",
                    "name",
                    "category",
                    "serial_number",
                    "make",
                    "model_name",
                )
            }
            command, kwargs = (
                assets.update_equipment_asset,
                {
                    "asset_id": asset_id,
                    "revision": revision,
                    "values": values,
                    "confirm_duplicate": request.POST.get("confirm_duplicate") == "yes",
                },
            )
        elif action == "move":
            try:
                kwargs = {
                    "asset_id": asset_id,
                    "revision": revision,
                    **_posted_place(request.POST),
                    "note": request.POST.get("note", ""),
                }
            except ValueError:
                kwargs = None
            command = assets.move_equipment_asset
        elif action == "set_status" and equipment_checks_open():
            command, kwargs = (
                assets.set_equipment_asset_status,
                {
                    "asset_id": asset_id,
                    "revision": revision,
                    "status": request.POST.get("status", ""),
                    "reason": request.POST.get("reason", ""),
                },
            )
        elif action == "retire":
            command, kwargs = (
                assets.retire_equipment_asset,
                {
                    "asset_id": asset_id,
                    "revision": revision,
                    "reason": request.POST.get("reason", ""),
                },
            )
        elif action == "restore":
            command, kwargs = (
                assets.restore_equipment_asset,
                {
                    "asset_id": asset_id,
                    "revision": revision,
                    "reason": request.POST.get("reason", ""),
                },
            )
        elif action == "add_to_inventory":
            try:
                kwargs = {
                    "asset_id": asset_id,
                    "revision": revision,
                    "item_id": str(uuid.UUID(request.POST.get("item_id", ""))),
                    "home_location_id": str(uuid.UUID(request.POST.get("home_location_id", ""))),
                    "variant_id": _optional_uuid(request.POST.get("variant_id")),
                    "condition_id": _optional_uuid(request.POST.get("condition_id")),
                }
            except ValueError:
                kwargs = None
            command = assets.add_asset_to_inventory
        else:
            command, kwargs = None, None
        if command is None or kwargs is None:
            status, error = 400, "Choose a valid asset action and complete its fields."
        else:
            body, failure = _run(request, user, command, **kwargs)
            if failure is None:
                return HttpResponseRedirect(
                    reverse("equipment-asset", args=[asset_id]) + "?saved=1"
                )
            status, error = failure
            if status == 403:
                return render(
                    request, "shell/forbidden.html", {"title": "Not permitted"}, status=403
                )
    inventory_options = assets.inventory_add_options(user)
    history = assets.place_history(user, asset_id)
    custody = assets.custody_contexts(user, [asset_id]).get(asset_id)
    place_options = assets.equipment_place_options(user)
    return _page(
        request,
        "asset_detail",
        {
            "title": record.name,
            "record": record,
            "history": history,
            "custody": custody,
            "status_label": STATUS_LABELS.get(record.status, record.status),
            "service": _service(
                user, record, record.in_inventory and inventory_options["enabled"], request.GET
            ),
            "inventory_options": inventory_options,
            "equipment_editable": not (
                inventory_options["enabled"]
                and (record.in_inventory or record.status in {"RETIRED", "WRITTEN_OFF"})
            ),
            "restore_editable": not (record.in_inventory and inventory_options["enabled"]),
            "vehicles": place_options["vehicles"],
            "storage_places": place_options["storage"],
            "named_places": place_options["named"],
            "show_add_to_inventory": (
                record.active
                and not (record.in_inventory and inventory_options["enabled"])
                and bool(inventory_options["homes"] and inventory_options["items"])
            ),
            "show_problems": equipment_checks_open(),
            "show_checking": check_access(user).may("open_join_inspection_session"),
            "open_problems": asset_problems.shown(user, asset_id=asset_id),
            "may_report_problem": record.active and "check_equipment" in groups,
            "groups": groups,
            "error": error,
            "form": request.POST if request.method == "POST" else {},
            "saved": request.method == "GET" and request.GET.get("saved") == "1",
        },
        status=(status if request.method == "POST" and error else 200),
    )
