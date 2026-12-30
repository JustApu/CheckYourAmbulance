"""Crew-facing pages for checking the items of an equipment asset (EQC-7, #840)."""

import json
import logging
import uuid
from zoneinfo import ZoneInfo

from django.db.models import F, OuterRef, Subquery, Window
from django.db.models.functions import RowNumber
from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict
from cya.equipment_maintenance.models import (
    EquipmentChecklistOpen,
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
    EquipmentChecklistVersionPublication,
)
from cya.equipment_maintenance.schedules import next_due_times, revisions
from cya.maintenance import asset_problems, assets
from cya.maintenance.check_gate import equipment_checks_page
from cya.maintenance.check_policy import check_access
from cya.maintenance.rule_pages import module_nav
from cya.routing.modules import EQUIPMENT_MAINTENANCE
from cya.shell import navigation
from cya.shell.templatetags.station_time import local_strftime
from cya.shell.views import deny_section
from cya.vehicle_checks import facade as vehicle_checks

REFUSED = "The change was not made. Review the form and try again."
logger = logging.getLogger(__name__)


def _user(request):
    user = request.cya_user
    if user is None:
        if request.method == "POST" and request.content_type == "application/json":
            return (
                None,
                None,
                JsonResponse({"status": "REJECTED", "code": "AUTHENTICATION_REQUIRED"}, status=401),
            )
        return None, None, sign_in_redirect(request)
    access = check_access(user)
    if not access.may("see_equipment_checks"):
        if request.method == "POST" and request.content_type == "application/json":
            return None, None, JsonResponse({"status": "REJECTED", "code": "FORBIDDEN"}, status=403)
        return (
            None,
            None,
            deny_section(request, user, navigation.roles_for(user), "VIEW_EQUIPMENT_MAINTENANCE"),
        )
    return user, access, None


def _asset(request, asset_id):
    try:
        value = str(uuid.UUID(str(asset_id)))
    except (ValueError, TypeError, AttributeError):
        raise Http404 from None
    record = assets.asset_contexts(request.cya_user, [value]).get(value)
    if record is None:
        raise Http404
    return value, record


def _quantity(value):
    """Turn a short whole-number form value into the command's integer type."""
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 7:
        return int(value)
    return value or None


def _version(organization_id, asset_id, now):
    opened = EquipmentChecklistOpen.objects.filter(
        organization_id=organization_id, asset_id=asset_id
    ).first()
    published = EquipmentChecklistVersionPublication.objects.filter(
        organization_id=organization_id, asset_id=asset_id
    )
    if opened is not None:
        published = published.filter(checklist_id=opened.checklist_id)
    return (
        EquipmentChecklistVersion.objects.filter(
            organization_id=organization_id,
            effective_at__lte=now,
            pk__in=published.values("version_id"),
        )
        .order_by("-effective_at", "-revision")
        .first()
    )


def _next_window(organization_id, checklist_id, now, zone):
    rows = revisions(organization_id, checklist_id)
    upcoming = [due for due in next_due_times(rows, now, 20) if due.opens_at > now]
    if not upcoming:
        return None
    due = upcoming[0]
    return {
        "due_at": due.due_at,
        "opens_at": due.opens_at,
        "grace_until": due.grace_until,
        "zone": zone,
        "due_local": due.due_at.astimezone(ZoneInfo(zone)),
        "opens_local": due.opens_at.astimezone(ZoneInfo(zone)),
    }


def _verified_problem(user, asset_id, problem_id):
    """What the page says about the problem whose repair a check verifies (VER-4, EQC-11)."""
    if problem_id is None:
        return None
    try:
        problem_id = str(uuid.UUID(problem_id))
    except ValueError:
        raise Http404 from None
    found = vehicle_checks.asset_problem(user, problem_id)
    if found is None or found["asset_id"] != asset_id:
        raise Http404
    scope = {str(row.asset_item_id): row.satisfied for row in found["scope"]}
    return {
        "id": problem_id,
        "summary": found["problem"].summary,
        "status": found["status"],
        "waiting": found["awaiting_verification"],
        "scope": scope,
        "left": sum(not satisfied for satisfied in scope.values()),
    }


@never_cache
@equipment_checks_page
@require_http_methods(["GET", "HEAD", "POST"])
def asset_check(request, asset_id):
    """A flat, read-only-first checklist; only an authorized checker gets session actions."""
    user, access, response = _user(request)
    if response:
        return response
    try:
        asset_id, record = _asset(request, asset_id)
    except Http404:
        if request.method == "POST" and request.content_type == "application/json":
            return JsonResponse({"status": "REJECTED", "code": "ASSET_NOT_FOUND"}, status=404)
        raise
    now = timezone.now()
    error, status = None, 200
    conflict = None
    conflict_item_id = None
    posted = request.POST if request.method == "POST" else None
    if request.method == "POST":
        is_json = request.content_type == "application/json"
        posted = request.POST
        if is_json:
            try:
                if len(request.body) > 256 * 1024:
                    raise ValueError("request too large")
                body = json.loads(request.body.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                return JsonResponse(
                    {
                        "status": "REJECTED",
                        "code": "MALFORMED_REQUEST",
                        "message": _refusal_message("MALFORMED_REQUEST"),
                    },
                    status=400,
                )
            if not isinstance(body, dict) or any(
                not isinstance(value, str) for value in body.values()
            ):
                return JsonResponse(
                    {
                        "status": "REJECTED",
                        "code": "MALFORMED_REQUEST",
                        "message": _refusal_message("MALFORMED_REQUEST"),
                    },
                    status=400,
                )
            from django.http import QueryDict

            posted = QueryDict("", mutable=True)
            posted.update(body)
        action = posted.get("action", "")
        operation_id = posted.get("operation_id")
        try:
            parsed_operation = uuid.UUID(operation_id or "")
        except (ValueError, TypeError, AttributeError):
            parsed_operation = None
        operation_id = (
            operation_id
            if parsed_operation is not None
            and parsed_operation.version == 4
            and str(parsed_operation) == operation_id
            else None
        )
        command = {
            "start": vehicle_checks.open_asset_check_session,
            "reopen": vehicle_checks.reopen_asset_check_session,
            "end": vehicle_checks.end_asset_check_session,
            "record": vehicle_checks.record_asset_check_for_page,
            "correct": vehicle_checks.correct_asset_check_for_page,
            "invalidate": vehicle_checks.invalidate_asset_check_for_page,
        }.get(action)
        if action == "start":
            values = {"asset_id": asset_id}
        elif action == "record":
            session_id_posted = posted.get("session_id", "")
            version_id = posted.get("equipment_version_id", "")
            item_id = posted.get("item_id", "")
            item_row = EquipmentChecklistVersionItem.objects.filter(
                organization_id=user.organization_id,
                asset_id=asset_id,
                version_id=version_id,
                item_id=item_id,
            ).first()
            outcome = posted.get("failure_outcome") or posted.get("outcome") or None
            verified_id = posted.get("verification_for_deficiency_id") or None
            deficiency = None
            # A failed verification is evidence for the problem that it names, and for no other.
            if verified_id is None and outcome in {"FAILED", "UNABLE_TO_INSPECT"}:
                existing_id = posted.get("existing_deficiency_id", "").strip()
                deficiency = (
                    {"existing_id": existing_id}
                    if existing_id
                    else {
                        "create": {
                            "category_id": posted.get("category_id", ""),
                            "severity": posted.get("severity", ""),
                            "summary": posted.get("summary", ""),
                            "description": posted.get("description", ""),
                        }
                    }
                )
            measurement = None
            if item_row and item_row.kind == "measurement":
                measurement = {
                    "value": posted.get("measurement_value", ""),
                    "unit": item_row.measurement_unit,
                }
            values = {
                "asset_id": asset_id,
                "item_id": item_id,
                "equipment_version_id": version_id,
                "session_id": session_id_posted or None,
                "outcome": outcome,
                "quantity": _quantity(posted.get("quantity", "")),
                "measurement": measurement,
                "observed_date": posted.get("observed_date") or None,
                "explanation": posted.get("explanation") or None,
                "basis_check_id": posted.get("basis_check_id") or None,
                "acknowledges_check_id": posted.get("acknowledges_check_id") or None,
                "deficiency": deficiency,
                "purpose": "VERIFICATION" if verified_id else "ROUTINE",
                "verification_for_deficiency_id": verified_id,
            }
            conflict_item_id = item_id
        elif action == "correct":
            check_id = posted.get("check_id", "")
            expected_tip = posted.get("expected_tip_check_id", "")
            measurement_value = posted.get("measurement_value") or None
            values = {
                "check_id": check_id,
                "expected_tip_check_id": expected_tip,
                "outcome": posted.get("outcome") or None,
                "quantity": _quantity(posted.get("quantity", "")),
                "measurement": (
                    {"value": measurement_value, "unit": posted.get("measurement_unit")}
                    if measurement_value is not None
                    else None
                ),
                "observed_date": posted.get("observed_date") or None,
                "explanation": posted.get("explanation") or None,
            }
        elif action == "invalidate":
            values = {
                "check_id": posted.get("check_id", ""),
                "explanation": posted.get("explanation", ""),
            }
        else:
            values = {"session_id": posted.get("session_id", "")}
        needs_session_permission = action in {"start", "reopen", "end", "record"}
        if (command is None or not operation_id) or (
            needs_session_permission
            and (
                not access.may("open_join_inspection_session")
                or (action in {"start", "record"} and not record.active)
            )
        ):
            if command is not None and not operation_id:
                if is_json:
                    return JsonResponse(
                        {
                            "status": "REJECTED",
                            "code": "MALFORMED_REQUEST",
                            "message": _refusal_message("MALFORMED_REQUEST"),
                        },
                        status=400,
                    )
                error, status = "Reload the page and try again.", 400
            else:
                if is_json:
                    return JsonResponse({"status": "REJECTED", "code": "FORBIDDEN"}, status=403)
                error, status = "Choose a valid equipment check action.", 403
        else:
            try:
                context = admin_pages.context_ids(user)
                context["operation_id"] = operation_id
                result = command(
                    **values,
                    **context,
                )
                if result.operation_reused:
                    if is_json:
                        return JsonResponse(
                            {"status": "REJECTED", "code": "OPERATION_REUSED"}, status=409
                        )
                    raise OperationConflict("operation id was already used")
                if is_json:
                    return JsonResponse(
                        {
                            "status": "COMMITTED",
                            "operation_id": operation_id,
                            "result": result.body,
                        }
                    )
                if action in {"start", "reopen"}:
                    return HttpResponseRedirect(
                        f"{request.path}?session={result.body['session_id']}"
                    )
                if action == "record" and values["verification_for_deficiency_id"]:
                    page = reverse("equipment-asset-check", args=[asset_id])
                    verified = uuid.UUID(values["verification_for_deficiency_id"])
                    return HttpResponseRedirect(f"{page}?verifies={verified}&saved=1")
                if action == "record":
                    return HttpResponseRedirect(
                        f"{request.path}?session={values['session_id']}&saved=1"
                    )
                return HttpResponseRedirect(f"{request.path}?saved=1")
            except CommandDenied:
                if is_json:
                    return JsonResponse({"status": "REJECTED", "code": "FORBIDDEN"}, status=403)
                return deny_section(
                    request,
                    user,
                    navigation.roles_for(user),
                    "CHECK_EQUIPMENT_EQUIPMENT_MAINTENANCE",
                )
            except vehicle_checks.CheckConflict as found:
                if is_json:
                    newest = dict(found.newest)
                    recorded_at = newest.get("server_recorded_at")
                    if recorded_at is not None:
                        station_recorded_at = recorded_at.astimezone(
                            ZoneInfo(user.organization.station_zone)
                        )
                        newest["station_recorded_at"] = local_strftime(
                            station_recorded_at, "%Y-%m-%d %H:%M"
                        )
                    return JsonResponse({"status": "CONFLICT", "newest": newest}, status=409)
                conflict = found.newest
                error = (
                    "Another person recorded a newer check for this item. Review the result below, "
                    "then save again if your result should still be recorded."
                )
                status = 409
            except admin_pages.UNAVAILABLE as unavailable:
                logger.error("equipment check action unavailable (%s)", type(unavailable).__name__)
                if is_json:
                    return JsonResponse({"status": "REJECTED", "code": "RETRY_LATER"}, status=503)
                error, status = REFUSED, 503
            except CommandRefused as refused:
                if is_json:
                    return JsonResponse(
                        {
                            "status": "REJECTED",
                            "code": refused.reason_code,
                            "message": _refusal_message(refused.reason_code),
                        },
                        status=409,
                    )
                error, status = _refusal_message(refused.reason_code), 409
            except vehicle_checks.CheckError as refused:
                path = refused.path
                if (
                    refused.code == "NOT_FOUND"
                    and path is None
                    and action == "record"
                    and posted.get("existing_deficiency_id", "").strip()
                ):
                    path = "deficiency.existing_id"
                if is_json:
                    return JsonResponse(
                        {
                            "status": "REJECTED",
                            "code": refused.code,
                            "path": path,
                            "message": _refusal_message(refused.code, path),
                        },
                        status=refused.status,
                    )
                error, status = _refusal_message(refused.code, path), refused.status
            except vehicle_checks.SessionError as refused:
                if is_json:
                    return JsonResponse(
                        {
                            "status": "REJECTED",
                            "code": refused.code,
                            "path": None,
                            "message": _refusal_message(refused.code),
                        },
                        status=409,
                    )
                error, status = _refusal_message(refused.code), 409
            except (OperationConflict, ValueError):
                if is_json:
                    return JsonResponse({"status": "REJECTED", "code": "NOT_ACCEPTED"}, status=409)
                error, status = REFUSED, 409
    current_version = _version(str(user.organization_id), asset_id, now)
    open_checklist = EquipmentChecklistOpen.objects.filter(
        organization_id=user.organization_id, asset_id=asset_id
    ).first()
    problem = _verified_problem(user, asset_id, request.GET.get("verifies"))
    # A verification is a check of its own, outside any session, of the items the repair left.
    verifying = problem if problem and problem["waiting"] else None
    session_id = request.GET.get("session")
    sessions = (
        vehicle_checks.asset_check_page_sessions(str(user.organization_id), asset_id, str(user.pk))
        if access.may("open_join_inspection_session") and not verifying
        else ()
    )
    for session in sessions:
        session["operation_id"] = admin_pages.new_operation_id()
    own_session = next((row for row in sessions if row["id"] == session_id), None)
    version = current_version
    if own_session:
        version = EquipmentChecklistVersion.objects.filter(
            organization_id=user.organization_id,
            asset_id=asset_id,
            pk=own_session["version_id"],
        ).first()
    session_id = own_session["id"] if own_session else None
    session_state = own_session["state"] if own_session else None
    checklist_in_use = bool(
        open_checklist and version and open_checklist.checklist_id == version.checklist_id
    )
    can_manage_session = access.may("open_join_inspection_session")
    can_start_session = bool(
        can_manage_session
        and record.active
        and current_version
        and open_checklist
        and not verifying
    )
    can_verify = bool(
        verifying
        and access.may("record_independent_check")
        and record.active
        and current_version
        and open_checklist
    )
    can_record = bool(
        can_manage_session
        and session_id
        and session_state == "OPEN"
        and record.active
        and checklist_in_use
    )
    show_pinned_version_notice = bool(
        own_session and current_version and version and current_version.pk != version.pk
    )
    items = []
    item_labels = {}
    page_state = {"due": {}, "due_times": (), "done": {}, "latest": {}}
    history = {}
    if version is not None:
        source = EquipmentChecklistVersionItem.objects.filter(
            organization_id=user.organization_id,
            version_id=version.pk,
            asset_id=asset_id,
        ).order_by("position")
        current_rows = list(source)
        current_item_ids = {str(row.item_id) for row in current_rows}
    else:
        current_rows, current_item_ids = [], set()
    published_versions = EquipmentChecklistVersion.objects.filter(
        organization_id=user.organization_id,
        asset_id=asset_id,
        effective_at__lte=now,
        pk__in=EquipmentChecklistVersionPublication.objects.filter(
            organization_id=user.organization_id, asset_id=asset_id
        ).values("version_id"),
    )
    if own_session and version is not None:
        published_versions = published_versions.filter(
            checklist_id=version.checklist_id, revision__lte=version.revision
        )
    revision_by_version = dict(published_versions.values_list("pk", "revision"))
    historical_rows = list(
        EquipmentChecklistVersionItem.objects.filter(
            organization_id=user.organization_id,
            asset_id=asset_id,
            version_id__in=revision_by_version,
        )
        .annotate(
            version_revision=Subquery(
                EquipmentChecklistVersion.objects.filter(
                    organization_id=OuterRef("organization_id"),
                    asset_id=OuterRef("asset_id"),
                    pk=OuterRef("version_id"),
                ).values("revision")[:1]
            )
        )
        .annotate(
            latest_for_item=Window(
                RowNumber(),
                partition_by=[F("item_id")],
                order_by=[F("version_revision").desc(), F("position").desc()],
            )
        )
        .filter(latest_for_item=1)
        .order_by("version_id", "position")
    )
    latest_item_rows = {}
    for row in historical_rows:
        item_id = str(row.item_id)
        previous = latest_item_rows.get(item_id)
        if (
            previous is None
            or revision_by_version[row.version_id] >= revision_by_version[previous.version_id]
        ):
            latest_item_rows[item_id] = row
    item_rows = [*current_rows]
    item_rows.extend(
        row
        for item_id, row in sorted(
            latest_item_rows.items(),
            key=lambda pair: (revision_by_version[pair[1].version_id], pair[1].position),
        )
        if item_id not in current_item_ids
    )
    if verifying:
        item_rows = [row for row in item_rows if str(row.item_id) in verifying["scope"]]
    item_ids = [str(row.item_id) for row in item_rows]
    item_labels = {str(row.item_id): row.name for row in item_rows}
    history_item_id = request.GET.get("history")
    before_check_id = request.GET.get("before")
    if (history_item_id is None) != (before_check_id is None):
        raise Http404
    if history_item_id is not None and history_item_id not in item_ids:
        raise Http404
    latest_due = None
    paused = False
    if item_ids:
        page_state = vehicle_checks.asset_check_page_state(
            str(user.organization_id), asset_id, item_ids, session_id=session_id, at=now
        )
        latest_due = page_state["due_times"][-1] if page_state["due_times"] else None
        paused = bool(latest_due and latest_due["paused"])
        try:
            history = vehicle_checks.asset_check_page_history(
                str(user.organization_id),
                asset_id,
                item_ids,
                history_item_id=history_item_id,
                before_check_id=before_check_id,
            )
        except ValueError:
            raise Http404 from None
        place_labels = assets.check_place_labels(
            user,
            asset_id,
            [check for item_id in item_ids for check in history.get(item_id, ())],
        )
        for item_id in item_ids:
            item_history = history.get(item_id, ())
            for check in item_history:
                check["place_display"] = place_labels.get(check["id"], "not recorded")
                if check["measurement"]:
                    check["measurement"]["value"] = _short_decimal(check["measurement"]["value"])
        for item_id in item_ids:
            item_history = history.get(item_id, ())
            for check in item_history:
                check["is_tip"] = not check["replaced"]
                check["operation_id"] = admin_pages.new_operation_id()
                check["can_correct"] = access.may("correct_check", author_id=check["actor_id"])
                check["can_invalidate"] = access.may(
                    "invalidate_others_check", author_id=check["actor_id"]
                )
        for row in item_rows:
            item_id = str(row.item_id)
            item_history = history.get(item_id, ())
            history_more_url = None
            if item_id in history.older_item_ids and item_history:
                query = request.GET.copy()
                query["history"] = item_id
                query["before"] = item_history[0]["id"]
                history_more_url = f"{request.path}?{query.urlencode()}#item-{item_id}"
            history_newest_url = None
            if history_item_id == item_id:
                query = request.GET.copy()
                query.pop("history", None)
                query.pop("before", None)
                query_string = query.urlencode()
                history_newest_url = f"{request.path}?{query_string}#item-{item_id}"
            due = page_state["due"].get(item_id)
            latest = page_state["latest"].get(item_id)
            if latest and latest.get("measurement"):
                latest["measurement"]["value"] = _short_decimal(latest["measurement"]["value"])
            items.append(
                {
                    "id": item_id,
                    "name": row.name,
                    "instructions": row.instructions,
                    "kind": row.kind,
                    "expected_count": row.expected_count,
                    "unit": row.count_unit or row.measurement_unit,
                    "minimum": row.measurement_min,
                    "maximum": row.measurement_max,
                    "can_derive_result": row.kind in {"count", "expiration_date"}
                    or (
                        row.kind == "measurement"
                        and (row.measurement_min is not None or row.measurement_max is not None)
                    ),
                    "latest": latest,
                    "due": due,
                    "done": bool(
                        due
                        and due["state"] == "SATISFIED"
                        or (due is None and page_state["done"].get(item_id, False))
                    ),
                    "show_late_limit": bool(
                        due
                        and due["late_limit_at"]
                        and due["state"] in {"DUE", "OVERDUE"}
                        and (due["state"] == "OVERDUE" or paused)
                    ),
                    "hide_due_label": bool(paused and due and due["state"] in {"DUE", "OVERDUE"}),
                    "history": item_history,
                    "history_more_url": history_more_url,
                    "history_newest_url": history_newest_url,
                    "history_open": history_item_id == item_id,
                    "operation_id": admin_pages.new_operation_id(),
                    "acknowledges_check_id": (
                        conflict["check_id"] if conflict and conflict_item_id == item_id else ""
                    ),
                    "history_only": item_id not in current_item_ids,
                    "verified": bool(verifying and verifying["scope"][item_id]),
                    "can_record": item_id in current_item_ids
                    and (can_record or (can_verify and not verifying["scope"][item_id])),
                    "form_values": (
                        posted
                        if posted is not None
                        and posted.get("action") == "record"
                        and posted.get("item_id") == item_id
                        else {}
                    ),
                }
            )
    exempt_items = (
        [item_labels.get(item_id, "Item") for item_id in latest_due["exempt"]] if latest_due else []
    )
    next_window = (
        _next_window(
            str(user.organization_id),
            str(version.checklist_id),
            now,
            user.organization.station_zone,
        )
        if version is not None and open_checklist
        else None
    )
    return render(
        request,
        "equipment_maintenance/asset_check.html",
        {
            "title": f"Check equipment · {record.name}",
            "record": record,
            "asset_id": asset_id,
            "user_id": str(user.pk),
            "station_zone": user.organization.station_zone,
            "items": items,
            "version": version,
            "session_id": session_id,
            "session_state": session_state,
            "show_pinned_version_notice": show_pinned_version_notice,
            "sessions": sessions,
            "session_operations": {
                "start": admin_pages.new_operation_id(),
                "end": admin_pages.new_operation_id(),
                "reopen": admin_pages.new_operation_id(),
            },
            "error": error,
            "open_problem_report": bool(
                error
                and posted
                and posted.get("action") == "record"
                and (posted.get("failure_outcome") or posted.get("outcome"))
                in {"FAILED", "UNABLE_TO_INSPECT"}
            ),
            "error_item_id": posted.get("item_id", "") if posted else "",
            "saved": request.GET.get("saved") == "1",
            "result": request.GET.get("result", ""),
            "operation_id": admin_pages.new_operation_id(),
            "open_problems": asset_problems.shown(user, asset_id=asset_id),
            "problem_options": vehicle_checks.asset_problem_choices(str(user.organization_id), now),
            "can_check": can_start_session,
            "can_manage_session": can_manage_session,
            "can_start_session": can_start_session,
            "problem": problem,
            "verifying": verifying,
            "can_see_schedule": access.may("see_equipment_checks"),
            "schedule_url": reverse("equipment-check-schedule", args=[asset_id])
            if access.may("see_equipment_checks")
            else None,
            "due_times": page_state["due_times"],
            "latest_due": latest_due,
            "exempt_items": exempt_items,
            "paused": paused,
            "next_window": next_window,
            "cya_module_nav": module_nav(EQUIPMENT_MAINTENANCE, access.groups, "assets"),
        },
        status=status,
    )


def _refusal_message(code, path=None):
    if code == "NOT_FOUND" and path == "deficiency.existing_id":
        return "That problem is no longer available. Choose another one or report a new problem."
    if code == "INVALID_OBSERVATION":
        return {
            "quantity": "Enter a whole-number count for this item.",
            "measurement": "Enter a valid measurement for this item.",
            "observed_date": "Enter a valid date read from this item.",
        }.get(path, "Enter a valid count, measurement, or date for this item.")
    if code == "MALFORMED_REQUEST" and path == "deficiency.create.category_id":
        return (
            "Choose a problem category and complete the problem details before saving this result."
        )
    if code == "MALFORMED_REQUEST" and path == "deficiency.existing_id":
        return "Choose an existing problem that is still open, or report a new problem."
    return {
        "INVALID_OBSERVATION": "Enter a valid count, measurement, or date for this item.",
        "INVALID_OUTCOME": "Choose a result that matches the value recorded for this item.",
        "EXPLANATION_REQUIRED": "Add a reason before saving Unable to inspect.",
        "DEFICIENCY_REQUIRED": "Choose an existing problem or complete the new problem details.",
        "MALFORMED_REQUEST": "The request could not be read. Review your entries and try again.",
        "DEFICIENCY_NOT_ALLOWED": "Problem details can only be saved with Failed or Unable to inspect.",
        "ASSET_RETIRED": "This asset is retired or written off, so no new check can be recorded.",
        "CHECKLIST_CHANGED": "The checklist changed. Review the current checklist before trying again.",
        "CHECKLIST_ENDED": "This session uses a checklist that has ended. Start a current session before recording a result.",
        "SESSION_IN_PROGRESS": "A check session is already in progress. Join that session before starting another.",
        "SESSION_DEADLINE_PASSED": "This session has reached its resume deadline. Start a new check session.",
        "VERIFICATION_NOT_PENDING": "This problem no longer waits for verification. Reload the page to see its status.",
        "NOT_IN_VERIFICATION_SCOPE": "This item no longer needs a check for this problem. Reload the page.",
        "NO_CHECKLIST": "There is no published checklist in use for this asset.",
        "SESSION_UNAVAILABLE": "This check session is no longer available. Review the page and try again.",
        "NOT_FOUND": "This check session or item is no longer available.",
    }.get(code, REFUSED)


def _short_decimal(value):
    text = str(value)
    return text.rstrip("0").rstrip(".") if "." in text else text
