"""What the pages of Equipment maintenance show and do about an asset's problem (EQC-11, #836).

They reach this through ``cya.vehicle_checks.facade``. The records, commands and words are those of
a vehicle's problem; the asset, the names of its items and who may do what come from Equipment
maintenance (``cya.deficiencies.subjects``). Nothing here checks who asks: the page does, and each
command decides again.
"""

from django.db.models import Count
from django.urls import reverse
from django.utils import timezone

from cya.authorization.policy import permitted
from cya.deficiencies import (
    acknowledgement,
    closure,
    commands,
    dependency,
    expansion,
    extensions,
    service,
    subjects,
    suspension,
)
from cya.deficiencies.models import Deficiency, DeficiencyAffectedItem, DeficiencyProjection
from cya.deficiencies.transitions import (
    ACTIVE_STATUSES,
    CLOSED_ADMINISTRATOR,
    CLOSED_UNVERIFIABLE,
    EMPTY_SCOPE_CLOSURE_STATUSES,
    STATUSES,
)
from cya.inspections import workflow_views as pages
from cya.inspections.workflows import deficiency_history, report_options, verification_scope
from cya.routing.modules import VEHICLE_CHECKS, module_is_subscribed
from cya.shell.navigation import roles_for

# At most this many open problems of each kind are offered for a link.
LINK_CHOICES = 100
DECISIONS = {"APPROVED": "Approved", "DENIED": "Denied", "DIFFERENT_DATE": "Different date"}

# What the page posts for each step -> the command, and the fields it takes.
STEPS = {
    "note": (dependency.add_progress_note, ("note",)),
    "dependency": (dependency.enter_dependency, ("explanation", "follow_up_at")),
    "dependency-revise": (dependency.revise_dependency, ("explanation", "follow_up_at")),
    "dependency-exit": (dependency.end_dependency, ("return_to",)),
    "extension": (extensions.request_extension, ("reason", "proposed_deadline")),
    "extension-decision": (
        extensions.decide_extension,
        ("request_event_id", "decision", "deadline", "explanation"),
    ),
    "assign": (commands.assign_deficiency, ("assignee_id",)),
    "deadline": (commands.set_deadline, ("deadline",)),
    "start-work": (commands.start_work, ()),
    "repair": (commands.record_correction, ()),
    "acknowledge": (
        acknowledgement.acknowledge_escalation,
        ("explanation", "action_plan", "period_days"),
    ),
    "regrade": (commands.regrade_severity, ("severity", "explanation")),
    "expand": (expansion.expand_scope, ("explanation", "items")),
    "suspend": (suspension.suspend_checks, ("explanation", "items")),
    "end-suspension": (suspension.end_suspension, ("suspension_id", "explanation")),
    "empty-scope-close": (closure.close_empty_scope, ("explanation",)),
    "admin-close": (closure.close_administrator, ("explanation",)),
    "admin-reopen": (closure.reopen_administrator, ("explanation",)),
    "link": (commands.add_link, ("related_deficiency_id",)),
    "unlink": (commands.remove_link, ("related_deficiency_id",)),
}
# A link changes no status and no event, so it cannot be stale.
WITHOUT_EVENT = frozenset({"link", "unlink"})
SAVED = {**pages.SAVED_NOTICES, "dependency-revise": "Dependency saved", "unlink": "Link removed"}


def step_fields(step):
    """The fields of a step; None for a step that does not exist."""
    return STEPS[step][1] if step in STEPS else None


def take_step(step, *, deficiency_id, expected_event_id, values, context):
    command, _fields = STEPS[step]
    if step not in WITHOUT_EVENT:
        values = {**values, "expected_event_id": expected_event_id}
    return command(deficiency_id=deficiency_id, about_asset=True, **values, **context)


def _projections(organization_id):
    return DeficiencyProjection.all_subjects.filter(
        organization_id=organization_id, deficiency__asset_id__isnull=False
    )


def listing(request, organization_id, named_assets):
    """One page of the assets' problems with its filters. ``named_assets(text)`` finds assets."""
    now = timezone.now()
    rows, filters = pages._deficiency_filters(
        request,
        organization_id,
        _projections(organization_id).select_related("deficiency", "severity_version", "assignee"),
        now=now,
        allowed_statuses=STATUSES,
        severity_options=pages.severity_filter_options(
            pages._severity_levels(organization_id, now)
        ),
        named_assets=named_assets,
    )
    page = pages._paginated_page(
        request,
        rows.order_by("-deficiency__reported_at", "-deficiency_id"),
        filter_query=filters["filter_query"],
    )
    for row in page["rows"]:
        row.status_label = pages.STATUS_LABELS[row.status]
    return {
        **filters,
        "filter_subject": "asset",
        "page": page,
        "filter_all_statuses_label": "All statuses, including closed and Reported in Error",
        "filter_total_label": "matching problem",
        "pagination_label": "Problem result pages",
    }


def summaries(organization_id, *, asset_id=None, problem_ids=None, limit=None):
    """An asset's open problems, all assets' or those with these ids; newest first."""
    rows = _projections(organization_id)
    if problem_ids is not None:
        rows = rows.filter(deficiency_id__in={str(value) for value in problem_ids})
    else:
        rows = rows.filter(status__in=ACTIVE_STATUSES)
    if asset_id is not None:
        rows = rows.filter(deficiency__asset_id=asset_id)
    return _summaries(rows, limit)


def open_counts(organization_id, asset_ids):
    """{asset id: the number of its open problems}, for the assets that have any."""
    rows = (
        _projections(organization_id)
        .filter(status__in=ACTIVE_STATUSES, deficiency__asset_id__in=asset_ids)
        .order_by()
        .values_list("deficiency__asset_id")
        .annotate(count=Count("pk"))
    )
    return {str(asset_id): count for asset_id, count in rows}


def _summaries(rows, limit=None):
    return [
        {
            "id": str(row.deficiency_id),
            "asset_id": row.deficiency.asset_id and str(row.deficiency.asset_id),
            "vehicle": row.deficiency.vehicle.display_name if row.deficiency.vehicle_id else None,
            "summary": row.deficiency.summary,
            "severity": row.severity_version.label,
            "reported_at": row.deficiency.reported_at,
            "status": pages.STATUS_LABELS.get(row.status, row.status),
            "url": subjects.problem_link(row.deficiency_id)
            if row.deficiency.asset_id
            else reverse("deficiencies-detail", args=[row.deficiency_id]),
        }
        for row in rows.select_related("deficiency__vehicle", "severity_version").order_by(
            "-deficiency__reported_at", "-deficiency_id"
        )[:limit]
    ]


def _of_vehicles(organization_id):
    """Vehicles' problems; none without Vehicle checks. Every user of the agency may see them."""
    if not module_is_subscribed(VEHICLE_CHECKS):
        return DeficiencyProjection.objects.none()
    return DeficiencyProjection.objects.filter(
        organization_id=organization_id, deficiency__vehicle_id__isnull=False
    )


def linked_asset_problems(user, deficiency):
    """The assets' problems linked to a vehicle's problem, for someone who may see both."""
    if not subjects.asset_access(user).may("see_equipment_checks"):
        return []
    _events, linked = deficiency_history(deficiency, all_subjects=True)
    ids = [row.pk for row in linked if row.asset_id is not None]
    return summaries(str(deficiency.organization_id), problem_ids=ids) if ids else []


def problem(user, deficiency_id):
    """Everything the page of one asset's problem shows; None if there is no such problem."""
    organization_id, now = str(user.organization_id), timezone.now()
    found = (
        Deficiency.all_subjects.filter(
            organization_id=organization_id, pk=deficiency_id, asset_id__isnull=False
        )
        .select_related("reporter", "severity_version", "category_version")
        .first()
    )
    if found is None:
        return None
    problem_id = str(found.pk)
    events, linked = deficiency_history(found, all_subjects=True)
    for event in events:
        event.status_label = pages.STATUS_LABELS[event.to_status]
        event.type_label = pages.EVENT_LABELS.get(event.event_type, event.event_type)
        event.decision_label = DECISIONS.get(event.decision, "")
    state = (
        _projections(organization_id)
        .filter(deficiency=found)
        .select_related("assignee", "severity_version")
        .first()
    )
    if state is None or not events or state.last_applied_event_id != events[-1].pk:
        raise ValueError("deficiency projection unavailable")
    may = subjects.asset_access(user).may
    active = state.status in ACTIVE_STATUSES
    scope = verification_scope(found) if state.status == "PENDING_VERIFICATION" else []
    waiting = service.dependency_state(organization_id, problem_id, about_asset=True)["dependency"]
    follow_up = waiting.get("follow_up_at") if waiting else None
    passed = follow_up is not None and follow_up <= now
    deadline = service.extension_state(organization_id, problem_id, about_asset=True)
    suspensions = suspension.suspension_state(organization_id, problem_id, about_asset=True)
    for row in suspensions["suspensions"]:
        row["end_label"] = pages.EVENT_LABELS.get(row["end_event_type"] or "", "")
    in_force = subjects.items_in_force(organization_id, str(found.asset_id), now)
    to_repair = service.correction_scope(organization_id, found, now) if active else []
    can_empty = (
        state.status in EMPTY_SCOPE_CLOSURE_STATUSES
        and may("close_empty_scope_deficiency")
        and not to_repair
    )
    steps = {
        "repair": state.status == "IN_PROGRESS"
        and may("record_deficiency_correction")
        and bool(to_repair),
        "start-work": state.status == "OPEN" and may("assign_deficiency_deadline"),
        "empty-scope-close": can_empty,
        "note": active and may("add_progress_note"),
        "dependency": state.status in ("OPEN", "IN_PROGRESS")
        and not waiting
        and may("update_external_dependency"),
        "dependency-revise": active and bool(waiting) and may("update_external_dependency"),
        "dependency-exit": active and bool(waiting) and may("update_external_dependency"),
        "extension": active
        and deadline["governing_deadline"] is not None
        and may("request_extension"),
        "extension-decision": active and may("decide_extension"),
        "assign": active and may("assign_deficiency_deadline"),
        "deadline": active and may("assign_deficiency_deadline"),
        "acknowledge": active and may("acknowledge_escalation"),
        "regrade": active and may("regrade_deficiency_severity"),
        "expand": state.status == "PENDING_VERIFICATION" and may("expand_verification"),
        "suspend": active and may("suspend_routine_checks"),
        "admin-close": active and may("explicit_deficiency_close"),
        "admin-reopen": state.status in (CLOSED_ADMINISTRATOR, CLOSED_UNVERIFIABLE)
        and may("explicit_deficiency_close"),
        "link": may("link_unlink_deficiencies"),
    }
    related = _related(user, organization_id, linked)
    suspended = {row["item_id"] for row in suspensions["suspensions"] if not row["ended_at"]}
    to_verify = {str(row.asset_item_id) for row in scope}
    return {
        "problem": found,
        "asset_id": str(found.asset_id),
        "status": pages.STATUS_LABELS[state.status],
        "awaiting_verification": state.status == "PENDING_VERIFICATION",
        "active": active,
        "severity": state.severity_version,
        "assignee": state.assignee,
        "events": events,
        "expected_event_id": str(state.last_applied_event_id),
        "deadline": deadline,
        "age_days": deadline["age_seconds"] // 86400,
        "dependency": waiting,
        "follow_up_passed": follow_up if passed else None,
        "follow_up_prefill": None if passed else follow_up,
        "affected": [
            (str(row.asset_item_id), str(row.asset_item_version_id))
            for row in DeficiencyAffectedItem.objects.filter(
                organization_id=organization_id, deficiency=found
            )
        ],
        "scope": scope,
        "suspensions": suspensions["suspensions"],
        "suspended": len(suspended),
        "pending_extensions": [
            row
            for row in deadline["requests"]
            if row["status"] == "PENDING" and not row["superseded"]
        ]
        if steps["extension-decision"]
        else [],
        "acknowledgement": acknowledgement.acknowledgement_state(
            organization_id, problem_id, about_asset=True
        )
        if steps["acknowledge"]
        else None,
        "severities": report_options(organization_id, now)["severities"]
        if steps["regrade"]
        else [],
        "expandable": sorted(set(in_force) - to_verify) if steps["expand"] else [],
        "suspendable": sorted({row.item_id for row in to_repair} - suspended)
        if steps["suspend"]
        else [],
        "in_force": in_force,
        "steps": steps,
        "related": related,
        "link_choices": _link_choices(user, organization_id, problem_id, related)
        if steps["link"]
        else {},
        "photo_warning": pages.PHOTO_WARNING,
        "photo_config": {
            "deficiency_id": problem_id,
            "closed": not active,
            "photos_url": f"{subjects.problem_link(problem_id)}photos",
        },
    }


def _links_vehicles(user):
    """A link to a vehicle's problem needs the right there too (EQC-11)."""
    return module_is_subscribed(VEHICLE_CHECKS) and permitted(
        "link_unlink_deficiencies", str(user.pk), roles_for(user)
    )


def _related(user, organization_id, linked):
    of_assets = [row.pk for row in linked if row.asset_id is not None]
    of_vehicles = [row.pk for row in linked if row.vehicle_id is not None]
    rows = summaries(organization_id, problem_ids=of_assets) if of_assets else []
    if of_vehicles:
        rows += _summaries(_of_vehicles(organization_id).filter(deficiency_id__in=of_vehicles))
    may = subjects.asset_access(user).may("link_unlink_deficiencies")
    on_vehicles = may and _links_vehicles(user)
    for row in rows:
        row["may_unlink"] = may if row["asset_id"] else on_vehicles
    return rows


def _link_choices(user, organization_id, problem_id, related):
    taken = {row["id"] for row in related} | {problem_id}
    vehicles = _of_vehicles(organization_id).filter(status__in=ACTIVE_STATUSES)
    return {
        "assets": [
            row for row in summaries(organization_id, limit=LINK_CHOICES) if row["id"] not in taken
        ],
        "vehicles": [row for row in _summaries(vehicles, LINK_CHOICES) if row["id"] not in taken]
        if _links_vehicles(user)
        else [],
    }
