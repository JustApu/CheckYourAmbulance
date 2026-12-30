"""Setup pages for an asset's own checklist (SPEC §11.12 EQC-2 to EQC-5)."""

import logging
import uuid
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict
from cya.core.local_time import resolve_local
from cya.equipment_maintenance import checklist_commands
from cya.equipment_maintenance.change_pages import (
    STALE_EFFECT,
    Confirmation,
    confirm_page,
    item_names,
    items_listed,
)
from cya.equipment_maintenance.models import (
    EquipmentChecklist,
    EquipmentChecklistDraft,
    EquipmentChecklistEnd,
    EquipmentChecklistOpen,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
    EquipmentChecklistVersionPublication,
)
from cya.equipment_maintenance.schedule_values import as_row, schedule_from_json
from cya.equipment_maintenance.schedule_words import schedule_text
from cya.maintenance import assets
from cya.maintenance.check_gate import equipment_checks_page
from cya.maintenance.check_policy import check_access
from cya.maintenance.rule_pages import module_nav
from cya.routing.modules import EQUIPMENT_MAINTENANCE
from cya.shell import navigation
from cya.shell.views import deny_section

logger = logging.getLogger(__name__)
INVALID = "The change could not be confirmed. Reload the page before trying again."
REFUSALS = {
    "ASSET_NOT_FOUND": "That asset was not found.",
    "ASSET_RETIRED": "A retired or written-off asset cannot have a checklist started or published.",
    "CHECKLIST_EXISTS": "This asset already has a checklist or draft. Reload the page.",
    "CHECKLIST_ENDED_OR_CHANGED": "That checklist is no longer active. Reload the page.",
    "CHECKLIST_NEEDS_ITEMS": "Publish a checklist only after it has at least one item.",
    "CHECKLIST_HAS_NO_VERSION": "That checklist has no published version. Reload the page.",
    "CHECKLIST_ALREADY_ENDED": "That checklist has already ended.",
    "INVALID_CHECKLIST_ITEMS": "The checklist has too many items or its item list is invalid.",
    "INVALID_CHECKLIST_REFERENCE": "The checklist reference is invalid. Reload the page.",
    "INVALID_CHECKLIST_REVISION": "The checklist draft changed. Reload the page.",
    "INVALID_CHECKLIST_ITEM_ID": "An item no longer belongs to this checklist. Reload the page.",
    "INVALID_ASSET_REFERENCE": "The asset reference is invalid. Reload the page.",
    "INVALID_EFFECTIVE_TIME": "Enter a valid effective date and time.",
    "EFFECTIVE_TIME_IN_PAST": "A checklist version cannot take effect in the past.",
    "SCHEDULED_VERSION_BLOCKS_EARLIER": (
        "A later version is already scheduled. Choose an effective time after its date."
    ),
    "STALE_CHECKLIST_DRAFT": "Someone else changed this draft. Reload the page before trying again.",
    "STALE_CHECKLIST_VERSION": "The checklist changed since this draft began. Reload the page.",
    "STALE_EFFECT": STALE_EFFECT,
    "REMOVED_CHECKLIST_ITEM": "An item removed from this draft cannot be added back to it.",
}


def refused_text(refusal):
    """What the page says; a refusal about one item names the item and what is wrong with it."""
    if refusal.reason_code == "INVALID_CHECKLIST_ITEM":
        return f"{refusal}."
    return REFUSALS.get(refusal.reason_code, "The request was not valid.")


def _user(request):
    user = request.cya_user
    if user is None:
        return None, sign_in_redirect(request)
    access = check_access(user)
    if not access.may("set_up_equipment_checks"):
        return None, deny_section(
            request, user, navigation.roles_for(user), "MANAGE_CHECKS_EQUIPMENT_MAINTENANCE"
        )
    return (user, access), None


def sees_module(access):
    """Whether the asset's page opens: check equipment and manage checks bring no view (MAZ-1)."""
    return "view" in access.groups


def _asset(request, asset_id):
    try:
        value = str(uuid.UUID(str(asset_id)))
    except (ValueError, TypeError, AttributeError):
        raise Http404 from None
    row = assets.asset_contexts(request.cya_user, [value]).get(value)
    if row is None:
        raise Http404
    return value, row


def _display_item(item, position):
    values = (
        dict(item)
        if isinstance(item, dict)
        else {
            "item_id": str(item.item_id),
            "name": item.name,
            "instructions": item.instructions,
            "kind": item.kind,
            "expected_count": item.expected_count,
            "count_unit": item.count_unit,
            "measurement_unit": item.measurement_unit,
            "measurement_min": item.measurement_min,
            "measurement_max": item.measurement_max,
        }
    )
    values["position"] = position
    values["unit"] = (
        values.get("unit") or values.get("count_unit") or values.get("measurement_unit") or ""
    )
    minimum = values.get("minimum", values.get("measurement_min"))
    maximum = values.get("maximum", values.get("measurement_max"))
    values["minimum"] = "" if minimum is None else minimum
    values["maximum"] = "" if maximum is None else maximum
    if values.get("expected_count") is None:
        values["expected_count"] = ""
    values["item_id"] = values.get("item_id") or ""
    values["draft_item_id"] = values.get("draft_item_id") or ""
    values["instructions"] = values.get("instructions") or ""
    return values


def _page(
    request,
    asset_id,
    *,
    error=None,
    status=200,
    posted_rows=None,
    posted_checklist_id=None,
    posted_source_version_id=None,
    posted_revision=None,
    posted_draft_id=None,
    reload_required=False,
    effective_at="",
):
    user, access = request._equipment_check_user
    record = request._equipment_check_asset
    organization_id = str(user.organization_id)
    opened = EquipmentChecklistOpen.objects.filter(
        organization_id=organization_id, asset_id=asset_id
    ).first()
    draft = EquipmentChecklistDraft.objects.filter(
        organization_id=organization_id, asset_id=asset_id
    ).first()
    active_checklist_id = str(opened.checklist_id) if opened else None
    draft_checklist_id = str(draft.checklist_id) if draft and draft.checklist_id else None
    display_checklist_id = active_checklist_id or draft_checklist_id
    if display_checklist_id is None:
        previous = (
            EquipmentChecklist.objects.filter(organization_id=organization_id, asset_id=asset_id)
            .order_by("-recorded_at", "-id")
            .first()
        )
        display_checklist_id = str(previous.id) if previous else None
    latest = None
    versions = []
    ended = None
    if display_checklist_id:
        latest = (
            EquipmentChecklistVersion.objects.filter(
                organization_id=organization_id,
                checklist_id=display_checklist_id,
                id__in=EquipmentChecklistVersionPublication.objects.filter(
                    organization_id=organization_id,
                    checklist_id=display_checklist_id,
                ).values("version_id"),
            )
            .order_by("-revision")
            .first()
        )
        versions = list(
            EquipmentChecklistVersion.objects.filter(
                organization_id=organization_id,
                checklist_id=display_checklist_id,
                id__in=EquipmentChecklistVersionPublication.objects.filter(
                    organization_id=organization_id,
                    checklist_id=display_checklist_id,
                ).values("version_id"),
            ).order_by("-revision")
        )
        ended = EquipmentChecklistEnd.objects.filter(
            organization_id=organization_id, checklist_id=display_checklist_id
        ).first()
    now = timezone.now()
    version_rows = [
        {
            "revision": version.revision,
            "effective_at": version.effective_at,
            "never_in_force": bool(ended and version.effective_at > ended.recorded_at),
            "takes_effect": not ended and version.effective_at > now,
        }
        for version in versions
    ]
    if posted_rows is not None:
        rows = posted_rows
    elif draft is not None:
        rows = [_display_item(item, i + 1) for i, item in enumerate(draft.items)]
    elif latest is not None and active_checklist_id:
        source_items = EquipmentChecklistVersionItem.objects.filter(
            organization_id=organization_id, version_id=latest.id
        ).order_by("position")
        rows = [_display_item(item, i + 1) for i, item in enumerate(source_items)]
    else:
        rows = []
    rows = [*rows, _display_item({"draft_item_id": "", "kind": "condition"}, len(rows) + 1)]
    zone = user.organization.station_zone
    latest_local = latest.effective_at.astimezone(ZoneInfo(zone)) if latest else None
    source_version_id = (
        str(draft.source_version_id or "")
        if draft
        else (str(latest.id) if latest and active_checklist_id else "")
    )
    expected_revision = (
        posted_revision if posted_revision is not None else (draft.revision if draft else 0)
    )
    expected_draft_id = (
        posted_draft_id if posted_draft_id is not None else (str(draft.id) if draft else "")
    )
    if posted_revision is not None:
        reload_required = reload_required or posted_revision != (draft.revision if draft else 0)
    if posted_draft_id is not None:
        reload_required = reload_required or posted_draft_id != (str(draft.id) if draft else "")
    current_checklist_id = draft_checklist_id or active_checklist_id or ""
    current_source_version_id = (
        str(draft.source_version_id)
        if draft and draft.source_version_id
        else (str(latest.id) if latest and active_checklist_id else "")
    )
    if posted_checklist_id is not None:
        reload_required = reload_required or posted_checklist_id != current_checklist_id
    if posted_source_version_id is not None:
        reload_required = reload_required or posted_source_version_id != current_source_version_id
    operation_ids = {
        name: admin_pages.new_operation_id() for name in ("save", "publish", "end", "discard")
    }
    notice = {
        "saved": "Draft saved.",
        "copied": "Draft started from the other asset's checklist. Publish it to put it in use.",
        "published": "Checklist version published.",
        "discarded": "Draft discarded.",
        "ended": "Checklist ended.",
    }.get(request.GET.get("result"))
    context = {
        "title": f"Checklist setup · {record.name}",
        "record": record,
        "asset_id": asset_id,
        "checklist_id": (
            posted_checklist_id if posted_checklist_id is not None else current_checklist_id
        ),
        "draft_checklist_id": draft_checklist_id or "",
        "active_checklist_id": active_checklist_id or "",
        "source_version_id": (
            posted_source_version_id if posted_source_version_id is not None else source_version_id
        ),
        "expected_revision": expected_revision,
        "expected_draft_id": expected_draft_id,
        "items": rows,
        "draft": draft,
        "latest": latest,
        "versions": version_rows,
        "ended": ended,
        "asset_active": record.active,
        "scheduled_at": (
            latest_local if not ended and latest_local and latest_local > now else None
        ),
        "effective_at": effective_at,
        "error": error,
        "reload_required": reload_required,
        "notice": notice,
        "operation_ids": operation_ids,
        "can_copy": record.active and opened is None and draft is None,
        "draft_schedule": (
            schedule_text(as_row(schedule_from_json(draft.schedule)))
            if draft and draft.schedule
            else None
        ),
        "leave_out_schedule": request.POST.get("leave_out_schedule") == "1",
        "sees_module": sees_module(access),
        "cya_module_nav": module_nav(EQUIPMENT_MAINTENANCE, access.groups, "assets"),
    }
    return render(request, "equipment_maintenance/checklist_setup.html", context, status=status)


def _answer(request, command, values):
    context = {
        **admin_pages.context_ids(request.cya_user),
        "user": request.cya_user,
        "operation_id": request.POST.get("operation_id"),
    }
    if not context["operation_id"]:
        return None, (400, "Reload the page before trying again.")
    try:
        return command(**values, **context), None
    except CommandDenied:
        return None, (403, "Not permitted.")
    except CommandRefused as refusal:
        conflict = {
            "STALE_CHECKLIST_DRAFT",
            "STALE_CHECKLIST_VERSION",
            "CHECKLIST_EXISTS",
            "CHECKLIST_ENDED_OR_CHANGED",
            "SCHEDULED_VERSION_BLOCKS_EARLIER",
            "STALE_EFFECT",
        }
        return None, (
            409 if refusal.reason_code in conflict else 400,
            refused_text(refusal),
        )
    except (OperationConflict, ValueError):
        return None, (409, "Reload the page and try again.")
    except admin_pages.UNAVAILABLE as error:
        logger.error("equipment checklist change unavailable (%s)", type(error).__name__)
        return None, (503, INVALID)


def _run(request, command, **values):
    result, failure = _answer(request, command, values)
    if failure:
        return None, failure
    if result.operation_reused:
        return None, (409, "Reload the page and try again.")
    return result.body, None


def _change(request, asset_id, command, values, words, result, new_names=None):
    """(the response, None), or (None, (status, text)) for a refusal.

    The response is the step that shows the effect on what is owed, or when that was confirmed, the
    page with the change made. ``words(change)`` words the step, and ``new_names`` has the names of
    items that no version has yet. A first version changes nothing that is owed, so it has no such
    step.
    """
    stale = False
    if "effect" in request.POST:
        _body, failure = _run(request, command, **values, effect=request.POST["effect"])
        if failure is None:
            return _done(asset_id, result), None
        stale = failure[1] == STALE_EFFECT
        if not stale:
            return None, failure
    effect, failure = _answer(request, command, {**values, "preview": True})
    if failure:
        # The command refuses it too, and records that. No effect has this digest.
        _body, recorded = _run(request, command, **values, effect="")
        return None, recorded or failure
    if effect is None:
        _body, failure = _run(request, command, **values)
        return (None, failure) if failure else (_done(asset_id, result), None)
    user, access = request._equipment_check_user
    organization_id = str(user.organization_id)
    checklist_id = effect.change.checklist_id
    page = confirm_page(
        request,
        access,
        words(effect.change),
        effect,
        names=item_names(organization_id, checklist_id) | (new_names or {}),
        stale=stale,
    )
    return page, None


def _done(asset_id, result):
    url = reverse("equipment-checklist", args=[asset_id])
    return HttpResponseRedirect(f"{url}?result={result}")


def _words(request, asset_id, **values):
    return Confirmation(
        title=f"Checklist · {request._equipment_check_asset.name}",
        back=reverse("equipment-checklist", args=[asset_id]),
        **values,
    )


def _version_words(request, asset_id, draft):
    """The step's words for the next version: which items it adds and removes."""

    def words(change):
        old = item_names(
            request.cya_user.organization_id,
            change.checklist_id,
            version_id=draft.source_version_id,
        )
        added = [item["name"] for item in draft.items if not item.get("item_id")]
        removed = [name for item_id, name in old.items() if item_id not in change.items]
        items = []
        if added:
            note = "A new item is owed from the first window that opens after the version applies."
            items.append(items_listed(added, label="New", kind="new", note=note))
        if removed:
            items.append(items_listed(removed, label="Removed", kind="removed"))
        return _words(
            request,
            asset_id,
            heading="Publish the next version",
            summary=(f"It has {len(draft.items)} item{'' if len(draft.items) == 1 else 's'}.",),
            items=tuple(items),
            button="Publish version",
        )

    return words


ITEM_FIELDS = (
    "item_id",
    "draft_item_id",
    "item_name",
    "instructions",
    "kind",
    "expected_count",
    "unit",
    "minimum",
    "maximum",
    "position",
)
DRAFT_FIELDS = frozenset(
    {
        "checklist_id",
        "source_version_id",
        "expected_revision",
        "expected_draft_id",
        "leave_out_schedule",
    }
)


def _posted_items(request, others=DRAFT_FIELDS):
    """The item rows of the form in their order; ``others`` are the fields it has besides.

    A wrong value also leaves its row and field on the request, so that the page can mark it.
    """
    allowed = {"csrfmiddlewaretoken", "operation_id", "remove_item", *ITEM_FIELDS, *others}
    if set(request.POST) - allowed:
        raise ValueError("the form includes unknown checklist fields")
    fields = {key: request.POST.getlist(key) for key in ITEM_FIELDS}
    size = len(fields["item_name"])
    if any(len(values) != size for values in fields.values()):
        raise ValueError("item fields do not have the same number of rows")
    removed = set(request.POST.getlist("remove_item"))
    rows = []
    for index in range(size):
        item_id = fields["item_id"][index].strip()
        draft_item_id = fields["draft_item_id"][index].strip()
        key = item_id or draft_item_id
        if key and key in removed:
            continue
        name = fields["item_name"][index].strip()
        instructions = fields["instructions"][index]
        kind = fields["kind"][index]
        unit = fields["unit"][index].strip()
        expected = fields["expected_count"][index].strip()
        minimum = fields["minimum"][index].strip()
        maximum = fields["maximum"][index].strip()
        if not any(
            (item_id, draft_item_id, name, instructions.strip(), unit, expected, minimum, maximum)
        ):
            continue
        fields_for_kind = {
            "condition": (unit, expected, minimum, maximum),
            "count": (minimum, maximum),
            "measurement": (expected,),
            "expiration_date": (unit, expected, minimum, maximum),
        }
        label = name or f"Item {index + 1}"
        if kind in fields_for_kind and any(fields_for_kind[kind]):
            raise ValueError(f"{label} has values that do not match its selected kind.")
        if not item_id and not draft_item_id:
            draft_item_id = str(uuid.uuid4())
        try:
            position = int(fields["position"][index])
        except ValueError:
            position = 0
        if position < 1:
            request._wrong_item = index, "position"
            raise ValueError(f"{label}: the position must be a whole number from 1.")
        item = {"name": name, "instructions": instructions, "kind": kind}
        item["item_id" if item_id else "draft_item_id"] = item_id or draft_item_id
        if kind == "count":
            if not expected.isascii() or not expected.isdigit():
                request._wrong_item = index, "expected_count"
                raise ValueError(f"{label}: the expected count must be a whole number, 0 or more.")
            item.update(expected_count=int(expected), unit=unit)
        elif kind == "measurement":
            item.update(unit=unit, minimum=minimum, maximum=maximum)
        rows.append((position, item))
    positions = [position for position, _item in rows]
    if len(set(positions)) != len(positions):
        raise ValueError("item positions must be unique")
    return [item for _position, item in sorted(rows)]


def _posted_display_rows(request):
    """Keep the submitted fields visible when a malformed row cannot be parsed."""
    fields = {name: request.POST.getlist(name) for name in ITEM_FIELDS}
    size = max((len(values) for values in fields.values()), default=0)
    removed = set(request.POST.getlist("remove_item"))
    wrong_row, wrong_field = getattr(request, "_wrong_item", (None, None))
    rows = []
    for index in range(size):
        values = {
            name: field[index] if index < len(field) else "" for name, field in fields.items()
        }
        identity = values["item_id"] or values["draft_item_id"]
        if identity and identity in removed:
            continue
        rows.append(
            _display_item(
                {
                    "item_id": values["item_id"],
                    "draft_item_id": values["draft_item_id"],
                    "name": values["item_name"],
                    "instructions": values["instructions"],
                    "kind": values["kind"],
                    "expected_count": values["expected_count"],
                    "unit": values["unit"],
                    "minimum": values["minimum"],
                    "maximum": values["maximum"],
                    "wrong": wrong_field if index == wrong_row else None,
                },
                values["position"] or index + 1,
            )
        )
    return rows


def _prepare(request, asset_id):
    user, response = _user(request)
    if response:
        return None, response
    request._equipment_check_user = user
    try:
        asset_id, record = _asset(request, asset_id)
    except Http404:
        raise
    request._equipment_check_asset = record
    return asset_id, None


@never_cache
@equipment_checks_page
@require_http_methods(["GET", "HEAD"])
def checklist_settings(request, asset_id):
    asset_id, response = _prepare(request, asset_id)
    if response:
        return response
    return _page(request, asset_id)


@never_cache
@equipment_checks_page
@require_http_methods(["POST"])
def save_draft(request, asset_id):
    asset_id, response = _prepare(request, asset_id)
    if response:
        return response
    expected_revision = -1
    checklist_id = request.POST.get("checklist_id", "")
    source_version_id = request.POST.get("source_version_id", "")
    expected_draft_id = request.POST.get("expected_draft_id", "")
    try:
        expected_revision = int(request.POST.get("expected_revision", ""))
    except (TypeError, ValueError):
        return _page(
            request,
            asset_id,
            error=REFUSALS["INVALID_CHECKLIST_REVISION"],
            status=400,
            posted_rows=_posted_display_rows(request),
            posted_checklist_id=checklist_id,
            posted_source_version_id=source_version_id,
            posted_revision=expected_revision,
            posted_draft_id=expected_draft_id,
            reload_required=True,
        )
    try:
        items = _posted_items(request)
    except (TypeError, ValueError) as error:
        return _page(
            request,
            asset_id,
            error=str(error) or "Check the item rows and draft revision.",
            status=400,
            posted_rows=_posted_display_rows(request),
            posted_checklist_id=checklist_id,
            posted_source_version_id=source_version_id,
            posted_revision=expected_revision,
            posted_draft_id=expected_draft_id,
        )
    _body, failure = _run(
        request,
        checklist_commands.save_checklist_draft,
        asset_id=asset_id,
        checklist_id=checklist_id or None,
        source_version_id=source_version_id or None,
        expected_revision=expected_revision,
        expected_draft_id=expected_draft_id or None,
        items=items,
        leave_out_schedule=request.POST.get("leave_out_schedule") == "1",
    )
    if failure:
        return _page(
            request,
            asset_id,
            error=failure[1],
            status=failure[0],
            posted_rows=[_display_item(item, index + 1) for index, item in enumerate(items)],
            posted_checklist_id=checklist_id,
            posted_source_version_id=source_version_id,
            posted_revision=expected_revision,
            posted_draft_id=expected_draft_id,
            reload_required=failure[0] == 409,
        )
    return HttpResponseRedirect(reverse("equipment-checklist", args=[asset_id]) + "?result=saved")


def _effective_at(request):
    raw = request.POST.get("effective_at", "").strip()
    if not raw:
        return None
    value = datetime.fromisoformat(raw)
    if value.tzinfo is not None:
        return value.astimezone(UTC)
    return resolve_local(value.date(), value.time(), request.cya_user.organization.station_zone)


@never_cache
@equipment_checks_page
@require_http_methods(["POST"])
def publish_draft(request, asset_id):
    asset_id, response = _prepare(request, asset_id)
    if response:
        return response
    revision = -1
    expected_draft_id = request.POST.get("expected_draft_id", "")
    try:
        revision = int(request.POST.get("expected_revision", ""))
    except (ValueError, TypeError):
        return _page(
            request,
            asset_id,
            error=REFUSALS["INVALID_CHECKLIST_REVISION"],
            status=400,
            posted_revision=revision,
            posted_draft_id=expected_draft_id,
            reload_required=True,
        )
    try:
        effective_at = _effective_at(request)
    except (ValueError, TypeError):
        return _page(
            request,
            asset_id,
            error=REFUSALS["INVALID_EFFECTIVE_TIME"],
            status=400,
            posted_revision=revision,
            posted_draft_id=expected_draft_id,
            effective_at=request.POST.get("effective_at", ""),
        )
    draft = EquipmentChecklistDraft.objects.filter(
        organization_id=request.cya_user.organization_id, asset_id=asset_id
    ).first()
    response, failure = _change(
        request,
        asset_id,
        checklist_commands.publish_checklist_draft,
        {
            "asset_id": asset_id,
            "expected_revision": revision,
            "expected_draft_id": expected_draft_id or None,
            "effective_at": effective_at,
        },
        _version_words(request, asset_id, draft),
        "published",
        {
            item["draft_item_id"]: item["name"]
            for item in (draft.items if draft else ())
            if not item.get("item_id")
        },
    )
    if failure:
        return _page(
            request,
            asset_id,
            error=failure[1],
            status=failure[0],
            effective_at=request.POST.get("effective_at", ""),
            posted_revision=revision,
            posted_draft_id=expected_draft_id,
            reload_required=failure[0] == 409,
        )
    return response


@never_cache
@equipment_checks_page
@require_http_methods(["POST"])
def discard_draft(request, asset_id):
    asset_id, response = _prepare(request, asset_id)
    if response:
        return response
    revision = -1
    expected_draft_id = request.POST.get("expected_draft_id", "")
    try:
        revision = int(request.POST.get("expected_revision", ""))
    except ValueError:
        return _page(
            request,
            asset_id,
            error=REFUSALS["STALE_CHECKLIST_DRAFT"],
            status=400,
            posted_revision=revision,
            posted_draft_id=expected_draft_id,
            reload_required=True,
        )
    _body, failure = _run(
        request,
        checklist_commands.discard_checklist_draft,
        asset_id=asset_id,
        checklist_id=request.POST.get("checklist_id") or None,
        expected_revision=revision,
        expected_draft_id=expected_draft_id or None,
    )
    if failure:
        return _page(
            request,
            asset_id,
            error=failure[1],
            status=failure[0],
            posted_revision=revision,
            posted_draft_id=expected_draft_id,
            reload_required=failure[0] == 409,
        )
    return HttpResponseRedirect(
        reverse("equipment-checklist", args=[asset_id]) + "?result=discarded"
    )


@never_cache
@equipment_checks_page
@require_http_methods(["POST"])
def end_active_checklist(request, asset_id):
    asset_id, response = _prepare(request, asset_id)
    if response:
        return response
    reason = request.POST.get("reason", "")
    response, failure = _change(
        request,
        asset_id,
        checklist_commands.end_checklist,
        {
            "asset_id": asset_id,
            "checklist_id": request.POST.get("checklist_id", ""),
            "reason": reason,
        },
        lambda _change: _words(
            request,
            asset_id,
            heading="End this checklist",
            summary=(f"Reason: {reason.strip()}", "Ending is permanent."),
            button="End checklist",
            after="No later check is due. A new checklist can be started for this asset.",
        ),
        "ended",
    )
    if failure:
        return _page(request, asset_id, error=failure[1], status=failure[0])
    return response
