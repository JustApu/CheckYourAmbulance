"""Storage-location administration page (SPEC 10.4, issue #726)."""

from urllib.parse import urlencode
from uuid import uuid4

from django.core.paginator import Paginator
from django.db import DatabaseError, models
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.fields import new_id
from cya.accounts.returns import sign_in_redirect
from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict
from cya.inventory import commands
from cya.inventory.access import current_entries, current_role_ids, resolve_access
from cya.inventory.models import LOCATION_EVENT_TYPES, StorageLocation, StorageLocationEvent
from cya.shell.views import deny_section

MAX_LOCATION_ROWS = 5000
LOCATIONS_PER_PAGE = 50
ACTION_CHOICES_LIMIT = 100


class LocationTreeTooLarge(ValueError):
    """The organization exceeds the bounded size supported by this page."""


def _deny_access(request, user):
    """Audit and return a denial response for unauthorized access."""
    from cya.shell import navigation

    return deny_section(request, user, navigation.roles_for(user), "MANAGE_STORAGE_LOCATIONS")


def _location_rows(organization_id):
    """Load a bounded, single-query snapshot of an organization's location tree."""
    rows = list(
        StorageLocation.objects.filter(organization_id=organization_id)
        .values("id", "parent_id", "name", "kind", "state")
        .order_by("name", "id")[: MAX_LOCATION_ROWS + 1]
    )
    if len(rows) > MAX_LOCATION_ROWS:
        raise LocationTreeTooLarge
    return rows


def _location_paths(rows):
    """Build the parent index from one tree snapshot without additional queries."""
    return {
        str(row["id"]): str(row["parent_id"]) if row["parent_id"] is not None else None
        for row in rows
    }


def _location_path(location_id, parents):
    """Build one target-to-root path from the bounded in-memory parent index."""
    path = []
    seen = set()
    current = str(location_id)
    while current is not None:
        if current in seen or current not in parents:
            return None
        seen.add(current)
        path.append(current)
        current = parents[current]
    return (*path, None)


def _manageable_location_ids(
    *, organization_id, role_ids, entries, include_retired=False, rows=None, parents=None
):
    """Return in-scope locations using one bounded tree query and in-memory paths."""
    rows = _location_rows(organization_id) if rows is None else rows
    parents = _location_paths(rows) if parents is None else parents
    manageable = set()
    for row in rows:
        if row["state"] != "ACTIVE" and not include_retired:
            continue
        path = _location_path(row["id"], parents)
        if (
            path
            and resolve_access(
                role_ids=role_ids,
                permission="manage_storage",
                location_path=path,
                entries=entries,
            ).allowed
        ):
            manageable.add(row["id"])
    return manageable


def _command_context(user):
    return {
        "organization_id": str(user.organization_id),
        "actor_id": str(user.pk),
        "operation_id": str(uuid4()),
        "correlation_id": str(uuid4()),
        "request_attempt_id": str(new_id()),
    }


def _run_location_action(request, user, *, can_manage_at_root=False):
    """Validate a form action and execute it through the audited location commands."""
    from cya.view_as.context import current_frame, refuse

    if current_frame() is not None:
        refuse("STORAGE_LOCATION_MANAGE")
        return "Location changes are unavailable while viewing as another user.", 403

    post = request.POST
    action = post.get("action", "")
    try:
        context = _command_context(user)
        location_id = post.get("location_id", "").strip()
        parent_value = post.get("parent_id", "").strip()
        parent_id = parent_value or None
        if action in {"create", "move"} and parent_id is None and not can_manage_at_root:
            return "Choose an active parent location.", 400
        if action == "create":
            name = post.get("name", "")
            kind = post.get("kind", "")
            commands.create_location(name=name, parent_id=parent_id, kind=kind, **context)
        elif action == "rename":
            commands.rename_location(location_id=location_id, name=post.get("name", ""), **context)
        elif action == "move":
            commands.move_location(location_id=location_id, parent_id=parent_id, **context)
        elif action == "retire":
            commands.retire_location(location_id=location_id, **context)
        elif action == "restore":
            commands.restore_location(location_id=location_id, **context)
        else:
            return "Choose a valid location action.", 400
    except CommandDenied:
        return None, 403
    except CommandRefused as exc:
        reason_code = getattr(exc, "reason_code", "")
        explanations = {
            "INVALID_LOCATION_NAME": "Enter a non-empty location name no longer than 200 characters.",
            "INVALID_LOCATION_KIND": "Choose Ordinary or Quarantine.",
            "SIBLING_NAME_EXISTS": "A location with that name already exists under this parent.",
            "LOCATION_CYCLE": "A location cannot be moved beneath itself or one of its descendants.",
            "PARENT_RETIRED": "Choose an active parent location.",
            "LOCATION_RETIRED": "Retired locations cannot be changed. Restore the location first.",
            "LOCATION_NOT_RETIRED": "Only a retired location can be restored.",
            "LOCATION_HAS_ACTIVE_CHILDREN": "Move or retire active child locations first.",
            "LOCATION_HAS_STOCK": "Move or dispose of stock before retiring this location.",
            "LOCATION_HAS_PROPERTY": "Reassign property before retiring this location.",
            "LOCATION_HAS_OPEN_COUNT": "Finish or close the open count before changing this location.",
            "LOCATION_IN_TRANSIT": "In-transit locations are managed by their transfer.",
        }
        status = 400 if reason_code in {"INVALID_LOCATION_NAME", "INVALID_LOCATION_KIND"} else 409
        return explanations.get(
            reason_code,
            "The location change was refused. Check the location and its current state.",
        ), status
    except OperationConflict:
        return "This request conflicted with another location change. Reload and try again.", 409
    except (ValueError, TypeError):
        return "The request was invalid. Check the location, parent, kind, and name.", 400
    return None, 303


@never_cache
@require_http_methods(["GET", "POST"])
def location_management(request):
    """Render and administer the storage-location page."""
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)

    try:
        inventory_roles = current_role_ids(user)
        inventory_entries = current_entries(
            organization_id=user.organization_id, role_ids=inventory_roles
        )
        rows = _location_rows(user.organization_id)
        parents = _location_paths(rows)
        manageable = _manageable_location_ids(
            organization_id=user.organization_id,
            role_ids=inventory_roles,
            entries=inventory_entries,
            include_retired=True,
            rows=rows,
            parents=parents,
        )
        manageable_active = _manageable_location_ids(
            organization_id=user.organization_id,
            role_ids=inventory_roles,
            entries=inventory_entries,
            rows=rows,
            parents=parents,
        )
        can_manage_at_root = resolve_access(
            role_ids=inventory_roles,
            permission="manage_storage",
            location_path=(None,),
            entries=inventory_entries,
        ).allowed
        if not can_manage_at_root and not manageable_active:
            return _deny_access(request, user)

        action_message = None
        action_status = 200
        if request.method == "POST":
            action_message, action_status = _run_location_action(
                request, user, can_manage_at_root=can_manage_at_root
            )
            if action_status == 403:
                return _deny_access(request, user)
            if action_status == 303:
                parameters = {
                    key: request.POST.get(key, "").strip()
                    for key in ("q", "target_q", "parent_q")
                    if request.POST.get(key, "").strip()
                }
                suffix = f"&{urlencode(parameters)}" if parameters else ""
                return redirect(f"{reverse('location-manage')}?saved=1{suffix}")

        location_rows = [row for row in rows if row["id"] in manageable]
        parent_data = {str(row["id"]): row["name"] for row in location_rows}
        names_by_id = {str(row["id"]): row["name"] for row in location_rows}
        ordered_locations = []
        kind_counts = {}
        for row in location_rows:
            parent_id = row["parent_id"]
            parent_name = parent_data.get(str(parent_id)) if parent_id is not None else None
            path_ids = _location_path(row["id"], parents) or ()
            visible_path = [
                names_by_id[item] for item in reversed(path_ids[:-1]) if item in names_by_id
            ]
            if parent_id is None:
                visible_path.insert(0, "(Agency root)")
            elif parent_name is None:
                visible_path.insert(0, "Parent outside your management scope")
            ordered_locations.append(
                {
                    **row,
                    "parent_name": parent_name,
                    "parent_out_of_scope": parent_id is not None and parent_name is None,
                    "path": " › ".join(visible_path),
                }
            )
            kind_counts[row["kind"]] = kind_counts.get(row["kind"], 0) + 1

        ordered_locations.sort(
            key=lambda row: (row["path"].casefold(), row["name"].casefold(), str(row["id"]))
        )
        query = (request.POST if request.method == "POST" else request.GET).get("q", "").strip()
        target_query = (
            (request.POST if request.method == "POST" else request.GET).get("target_q", "").strip()
        )
        parent_query = (
            (request.POST if request.method == "POST" else request.GET).get("parent_q", "").strip()
        )
        filtered_locations = [
            row
            for row in ordered_locations
            if not query or query.casefold() in row["path"].casefold()
        ]
        target_matches = [
            row
            for row in ordered_locations
            if not target_query or target_query.casefold() in row["path"].casefold()
        ]
        parent_matches = [
            row
            for row in ordered_locations
            if row["state"] == "ACTIVE"
            and (not parent_query or parent_query.casefold() in row["path"].casefold())
        ]
        target_locations = target_matches[:ACTION_CHOICES_LIMIT]
        active_locations = parent_matches[:ACTION_CHOICES_LIMIT]

        manageable_ids = list(manageable)
        event_counts = (
            StorageLocationEvent.objects.filter(
                location_id__in=manageable_ids,
                event_type__in=LOCATION_EVENT_TYPES,
            )
            .values("location_id")
            .annotate(count=models.Count("id"))
        )
        event_counts_dict = {item["location_id"]: item["count"] for item in event_counts}
        for row in ordered_locations:
            row["event_count"] = event_counts_dict.get(row["id"], 0)

        page = Paginator(filtered_locations, LOCATIONS_PER_PAGE).get_page(request.GET.get("page"))
    except DatabaseError:
        return HttpResponse("Storage locations could not be loaded. Please retry.", status=503)
    except LocationTreeTooLarge:
        return HttpResponse("The location list is too large to display safely.", status=503)
    except ValueError:
        return _deny_access(request, user)

    saved = request.GET.get("saved") == "1"
    return render(
        request,
        "inventory/location-management.html",
        {
            "locations": page,
            "all_locations": target_locations,
            "has_more_target_locations": len(target_matches) > ACTION_CHOICES_LIMIT,
            "has_more_parent_locations": len(parent_matches) > ACTION_CHOICES_LIMIT,
            "query": query,
            "target_query": target_query,
            "parent_query": parent_query,
            "kind_counts": kind_counts,
            "active_locations": active_locations,
            "can_manage_at_root": can_manage_at_root,
            "action_message": action_message,
            "action_status": action_status,
            "saved": saved,
        },
        status=action_status,
    )
