"""Inventory access administration and per-user access explanations (SPEC IAZ-4, IAZ-6)."""

import logging
import uuid

from django.db import DatabaseError
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.fields import new_id
from cya.accounts.models import User
from cya.accounts.returns import sign_in_redirect
from cya.authorization.backend import AuthorizationUnavailable
from cya.authorization.models import CustomRole
from cya.core.audit_commands import (
    CommandDenied,
    CommandRefused,
    OperationConflict,
    OutcomeUnknown,
    RetryLater,
)
from cya.core.audit_transactions import AuditPersistenceFailure
from cya.inventory.access import (
    current_entries,
    current_role_ids,
    effective_access,
    explain_access,
    location_path,
    resolve_access,
)
from cya.inventory.grants import set_inventory_grant
from cya.inventory.models import (
    INVENTORY_BUILTIN_ROLES,
    INVENTORY_GRANT_PERMISSIONS,
    StorageLocation,
)
from cya.routing.context import selected
from cya.routing.modules import CORE, INVENTORY, module_is_subscribed, require_module

logger = logging.getLogger(__name__)
CHOICE_PAGE_SIZE = 100
PERMISSION_LABELS = {
    "view_stock": "View stock",
    "withdraw": "Withdraw",
    "manage_stock": "Manage stock",
    "adjust": "Adjust stock",
    "manage_storage": "Manage storage",
    "manage_access": "Manage access",
    "catalog": "Catalog",
    "financial_view": "View financial information",
    "financial_manage": "Manage financial information",
    "property": "Manage accountable property",
    "directory": "Recipient directory",
    "inventory_settings": "Inventory settings",
    "backdate_beyond_window": "Backdate beyond the configured window",
}


def _can_manage(actor, location_id):
    return effective_access(user=actor, permission="manage_access", location_id=location_id).allowed


def _deny_access(request, user):
    from cya.shell import navigation
    from cya.shell.views import deny_section

    return deny_section(
        request,
        user,
        navigation.roles_for(user),
        "MANAGE_INVENTORY_ACCESS",
    )


def _manageable_location_ids(*, organization_id, role_ids, entries):
    """Return active locations where any current role can manage access.

    Walk the tenant's location tree once, carrying each role's nearest manage-access decision.
    The page can then paginate only locations that the actor may manage, without exposing names
    or counts from locations outside their scope.
    """
    scoped_effects = {}
    root_entries = ()
    for entry in entries:
        if entry.permission != "manage_access" or entry.role_id not in role_ids:
            continue
        if entry.location_id is None:
            root_entries += (entry,)
        else:
            scoped_effects[(entry.location_id, entry.role_id)] = entry.effect
    root_allowed = resolve_access(
        role_ids=role_ids,
        permission="manage_access",
        location_path=(None,),
        entries=root_entries,
    ).allowed
    has_scoped_allow = any(effect == "ALLOW" for effect in scoped_effects.values())
    if not root_allowed and not has_scoped_allow:
        return set()

    rows = list(
        StorageLocation.objects.filter(organization_id=organization_id).values_list(
            "id", "parent_id", "state"
        )
    )
    parents = {
        str(location_id): str(parent_id) if parent_id is not None else None
        for location_id, parent_id, _state in rows
    }
    states = {str(location_id): state for location_id, _parent_id, state in rows}
    children = {}
    for location_id, parent_id in parents.items():
        if parent_id is not None and parent_id not in parents:
            raise ValueError("invalid location hierarchy")
        children.setdefault(parent_id, []).append(location_id)

    current = {}
    for entry in root_entries:
        current[entry.role_id] = entry.effect
    missing = object()
    manageable = set()
    visited = set()
    stack = [(location_id, False, None) for location_id in reversed(children.get(None, ()))]
    while stack:
        location_id, exiting, changes = stack.pop()
        if exiting:
            for role_id, previous in changes:
                if previous is missing:
                    current.pop(role_id, None)
                else:
                    current[role_id] = previous
            continue
        if location_id in visited:
            raise ValueError("invalid location hierarchy")
        visited.add(location_id)
        changes = []
        for role_id in role_ids:
            effect = scoped_effects.get((location_id, role_id))
            if effect is not None:
                changes.append((role_id, current.get(role_id, missing)))
                current[role_id] = effect
        if states[location_id] == "ACTIVE" and "ALLOW" in current.values():
            manageable.add(location_id)
        stack.append((location_id, True, changes))
        stack.extend(
            (child_id, False, None) for child_id in reversed(children.get(location_id, ()))
        )
    if len(visited) != len(parents):
        raise ValueError("invalid location hierarchy")
    return manageable


def _choice_value(request, key, default=""):
    if request.method == "POST" and key in request.POST:
        return request.POST.get(key, default)
    return request.GET.get(key, default)


def _unavailable(request):
    return render(
        request,
        "authorization/inventory_access.html",
        {
            "title": "Inventory access unavailable",
            "error": "Access could not be verified. Reload the page before making a change.",
            "status": 503,
            "manageable_scopes": (),
            "permissions": tuple(
                (key, PERMISSION_LABELS[key]) for key in INVENTORY_GRANT_PERMISSIONS
            ),
            "roles": (),
            "operation_id": str(uuid.uuid4()),
        },
        status=503,
    )


def _page(
    request,
    user,
    *,
    error="",
    status=200,
    location_id=None,
    permission="",
    subject_id="",
    explanation=None,
    operation_id=None,
):
    inventory_available = module_is_subscribed(INVENTORY)
    location_query = (
        _choice_value(request, "location_q").strip()[:100] if inventory_available else ""
    )
    try:
        location_offset = (
            max(0, int(_choice_value(request, "location_offset", "0")))
            if inventory_available
            else 0
        )
        role_offset = max(0, int(_choice_value(request, "role_offset", "0")))
    except ValueError:
        location_offset = role_offset = 0
    location_offset, role_offset = min(location_offset, 1000000), min(role_offset, 1000000)
    try:
        actor_roles = current_role_ids(user)
        actor_entries = current_entries(organization_id=user.organization_id, role_ids=actor_roles)
        root_allowed = resolve_access(
            role_ids=actor_roles,
            permission="manage_access",
            location_path=(None,),
            entries=actor_entries,
        ).allowed
        manageable_location_ids = (
            _manageable_location_ids(
                organization_id=user.organization_id,
                role_ids=actor_roles,
                entries=actor_entries,
            )
            if inventory_available
            else set()
        )
    except (DatabaseError, AuthorizationUnavailable, ValueError):
        logger.error("inventory access page data unavailable")
        return _unavailable(request)
    if not root_allowed and not manageable_location_ids:
        return _deny_access(request, user)

    location_rows = (
        StorageLocation.objects.filter(
            organization_id=user.organization_id,
            state="ACTIVE",
            pk__in=manageable_location_ids,
        )
        if inventory_available and manageable_location_ids
        else StorageLocation.objects.none()
    )
    if location_query:
        location_rows = location_rows.filter(name__icontains=location_query)
    try:
        locations = list(
            location_rows.order_by("name", "id")[
                location_offset : location_offset + CHOICE_PAGE_SIZE + 1
            ]
        )
    except DatabaseError:
        logger.error("inventory access page locations unavailable")
        return _unavailable(request)
    location_more = len(locations) > CHOICE_PAGE_SIZE
    locations = locations[:CHOICE_PAGE_SIZE]
    scopes = [("root", "Agency root", None)] if root_allowed else []
    scopes.extend((str(row.pk), row.name, str(row.pk)) for row in locations)
    manageable = []
    for value, label, location_id in scopes:
        try:
            path = location_path(location_id, organization_id=user.organization_id)
            if resolve_access(
                role_ids=actor_roles,
                permission="manage_access",
                location_path=path,
                entries=actor_entries,
            ).allowed:
                manageable.append((value, label))
        except (DatabaseError, AuthorizationUnavailable, ValueError):
            logger.error("inventory access scope could not be resolved")
            error = "Access could not be verified. Reload the page before making a change."
            status = 503
            manageable = []
            break
    if status == 503:
        return _unavailable(request)
    role_query = _choice_value(request, "role_q").strip()[:100]
    role_rows_query = CustomRole.objects.filter(organization_id=user.organization_id, active=True)
    if role_query:
        role_rows_query = role_rows_query.filter(name__icontains=role_query)
    try:
        role_rows = (
            list(
                role_rows_query.order_by("name", "id")[
                    role_offset : role_offset + CHOICE_PAGE_SIZE + 1
                ]
            )
            if manageable
            else []
        )
    except (DatabaseError, AuthorizationUnavailable):
        logger.error("inventory access role choices unavailable")
        return _unavailable(request)
    role_more = len(role_rows) > CHOICE_PAGE_SIZE
    role_rows = role_rows[:CHOICE_PAGE_SIZE]
    builtin_labels = {
        "CREW": "Crew",
        "SUPERVISOR": "Supervisor",
        "SUPPLY_OFFICER": "Supply Officer",
        "VEHICLE_OFFICER": "Vehicle Officer",
        "ADMINISTRATOR": "Administrator",
    }
    roles = [("built_in", role, builtin_labels[role]) for role in INVENTORY_BUILTIN_ROLES]
    roles.extend(("custom", str(row.pk), row.name) for row in role_rows)
    role_labels = dict(builtin_labels)
    role_labels.update({str(row.pk): row.name for row in role_rows})
    if explanation:
        explanation_role_ids = {
            item["role_id"]
            for item in explanation.get("roles", ())
            if item["role_id"] not in builtin_labels
        }
        if explanation_role_ids:
            try:
                role_labels.update(
                    {
                        str(role_id): name
                        for role_id, name in CustomRole.objects.filter(
                            organization_id=user.organization_id, pk__in=explanation_role_ids
                        ).values_list("pk", "name")
                    }
                )
            except (DatabaseError, AuthorizationUnavailable):
                logger.error("inventory access explanation labels unavailable")
                return _unavailable(request)
    location_labels = {value or "root": label for value, label in manageable}
    if explanation:
        explanation_location_ids = {
            item["location_id"]
            for item in explanation.get("roles", ())
            if item["location_id"] is not None
        }
        if explanation_location_ids:
            try:
                location_labels.update(
                    {
                        str(location_id): name
                        for location_id, name in StorageLocation.objects.filter(
                            organization_id=user.organization_id, pk__in=explanation_location_ids
                        ).values_list("pk", "name")
                    }
                )
            except DatabaseError:
                logger.error("inventory access explanation locations unavailable")
                return _unavailable(request)
        explanation["roles"] = tuple(
            {
                **item,
                "role_label": role_labels.get(item["role_id"], "Custom Inventory role"),
                "location_label": location_labels.get(
                    item["location_id"] or "root",
                    f"Storage location {item['location_id']}"
                    if item["location_id"] is not None
                    else "Agency root",
                ),
                # IAZ-6 (issue #686): name the other stock permission when it decided.
                "reason": {
                    "manage_stock": "allowed through manage stock",
                    "view_stock": "denied because view stock is denied",
                }.get(item.get("via"), ""),
            }
            for item in explanation["roles"]
        )
        explanation["allowing_roles"] = tuple(
            role_labels.get(role_id, "Custom Inventory role")
            for role_id in explanation["allowing_roles"]
        )
    return render(
        request,
        "authorization/inventory_access.html",
        {
            "title": "Inventory access",
            "error": error,
            "status": status,
            "inventory_available": inventory_available,
            "manageable_scopes": manageable,
            "selected_location": str(location_id) if location_id else "root",
            "permissions": tuple(
                (key, PERMISSION_LABELS[key]) for key in INVENTORY_GRANT_PERMISSIONS
            ),
            "selected_permission": permission,
            "subject_id": subject_id,
            "explanation": explanation,
            "roles": roles,
            "custom_roles": role_rows,
            "location_query": location_query,
            "role_query": role_query,
            "location_more": location_more,
            "role_more": role_more,
            "location_offset": location_offset,
            "role_offset": role_offset,
            "scope_page_empty": not manageable,
            "operation_id": operation_id or str(uuid.uuid4()),
        },
        status=status,
    )


@never_cache
@require_module(CORE)
@require_http_methods(["GET", "POST"])
def access(request):
    user = request.cya_user
    if user is None:
        return sign_in_redirect(request)
    if module_is_subscribed(INVENTORY):
        selection = selected()
        if selection is not None and selection.routed and selection.offboarding_id is None:
            try:
                from cya.authorization.inventory_bootstrap import (
                    ensure_inventory_access_bootstrap,
                    inventory_access_bootstrap_pending,
                )

                pending = inventory_access_bootstrap_pending(selection.agency_id)
            except Exception as exc:
                logger.error("Inventory access bootstrap unavailable (%s)", type(exc).__name__)
                return _unavailable(request)
            if pending:
                from cya.view_as.context import guard_effect

                guard_effect("AGENCY_STATE_WRITE")
                try:
                    ensure_inventory_access_bootstrap(selection.agency_id)
                except Exception as exc:
                    logger.error("Inventory access bootstrap unavailable (%s)", type(exc).__name__)
                    return _unavailable(request)
    if request.method == "GET":
        return _page(request, user)
    stage = request.POST.get("stage")
    if stage == "explain":
        try:
            location_value = request.POST.get("location_id", "root")
            location_id = None if location_value == "root" else location_value
            if location_id is not None and not module_is_subscribed(INVENTORY):
                raise PermissionError
            if not _can_manage(user, location_id):
                raise PermissionError
            permission = request.POST.get("permission", "")
            if permission not in PERMISSION_LABELS:
                return _page(
                    request,
                    user,
                    error="Choose a user, permission and location in your organization.",
                    status=400,
                )
            subject_email = request.POST.get("subject_email", "").strip()
            matches = list(
                User.objects.filter(
                    organization_id=user.organization_id,
                    email__iexact=subject_email,
                ).order_by("pk")[:2]
            )
            if len(matches) != 1:
                raise User.DoesNotExist
            result = explain_access(
                actor=user,
                subject=matches[0],
                permission=permission,
                location_id=location_id,
            )
        except User.DoesNotExist:
            return _page(
                request,
                user,
                error="Choose a user, permission and location in your organization.",
                status=400,
            )
        except PermissionError:
            return _deny_access(request, user)
        except ValueError:
            return _deny_access(request, user)
        except (DatabaseError, AuthorizationUnavailable):
            logger.error("inventory access explanation unavailable")
            return _page(
                request,
                user,
                error="Access could not be verified. Reload the page to try again.",
                status=503,
            )
        return _page(
            request,
            user,
            location_id=location_id,
            permission=permission,
            subject_id=subject_email,
            explanation=result,
        )
    if stage != "grant":
        return _page(
            request,
            user,
            error="The request was not valid. Reload the page and try again.",
            status=400,
        )
    operation_id = ""
    try:
        role_kind, separator, role_value = request.POST.get("role", "").partition(":")
        if not separator:
            raise ValueError
        built_in_role, custom_role_id = (
            (role_value, None) if role_kind == "built_in" else (None, role_value)
        )
        operation_id = request.POST.get("operation_id", "")
        if uuid.UUID(operation_id).version != 4:
            raise ValueError
        result = set_inventory_grant(
            built_in_role=built_in_role,
            custom_role_id=custom_role_id,
            permission=request.POST.get("permission", ""),
            location_id=(
                None
                if request.POST.get("location_id") == "root"
                else request.POST.get("location_id") or None
            ),
            effect=request.POST.get("effect", ""),
            organization_id=str(user.organization_id),
            actor_id=str(user.pk),
            operation_id=operation_id,
            correlation_id=str(uuid.uuid4()),
            request_attempt_id=str(new_id()),
        )
    except CommandRefused as exc:
        messages = {
            "NO_CHANGE": "The selected role already has that grant state at this scope.",
            "LAST_ROOT_ACCESS_MANAGER": (
                "The change would leave no active user with agency-root access management."
            ),
        }
        message = messages.get(
            getattr(exc, "reason_code", ""),
            "The grant change was refused. Check the details and current access.",
        )
        return _page(request, user, error=message, status=409, operation_id=operation_id)
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except OperationConflict:
        return _page(
            request,
            user,
            error="That request id was already used for different details. Reload and try again.",
            status=409,
        )
    except ValueError:
        return _page(
            request,
            user,
            error="The request was not valid. Check the role, permission, location and effect.",
            status=400,
            operation_id=operation_id,
        )
    except (
        OutcomeUnknown,
        RetryLater,
        AuditPersistenceFailure,
        AuthorizationUnavailable,
        DatabaseError,
    ):
        logger.error("inventory grant change unavailable")
        return _page(
            request,
            user,
            error="The change could not be confirmed. Reload access before trying again.",
            status=503,
            operation_id=operation_id,
        )
    if result.operation_reused:
        return _page(
            request,
            user,
            error="That request id was used for different details. No new change was made.",
            status=409,
        )
    return HttpResponseRedirect(reverse("inventory-access") + "?saved=1")
