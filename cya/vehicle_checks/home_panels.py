"""The Vehicle checks panels on the signed-in Home screen and the Problems badge (issue #739).

Core's Home (cya/shell/home.py) reads these through the ``HOME_PANELS`` registry hook
(cya/vehicle_checks/registry.py, cya/vehicle_checks/facade.py) instead of importing this module's
data: the bodies below are the readers that used to live in cya/shell/home.py, moved unchanged.
Each only reads. Core guards every call, so a panel that fails shows its "unavailable" note
without breaking the page.
"""

from django.db.models import Count, Q
from django.urls import reverse


def in_progress(user, now):
    """The user's open sessions, most recently active first, with checked counts."""
    from cya.checks.models import CheckRecord
    from cya.inspections.models import SessionParticipant, SessionProjection
    from cya.shell.home import MAX_IN_PROGRESS

    org = user.organization_id
    mine = SessionParticipant.objects.filter(organization_id=org, user=user).values("session_id")
    found = (
        SessionProjection.objects.filter(
            organization_id=org,
            session__vehicle_id__isnull=False,
            session__in=mine,
            state="OPEN",
            ends_at__gt=now,  # at its end instant a session reads as Incomplete (SES-9)
        )
        .select_related("session__vehicle", "session__checklist_version__template")
        .order_by("-last_activity_at", "-pk")[:MAX_IN_PROGRESS]
    )
    rows = []
    for projection in found:
        session = projection.session
        counts = CheckRecord.objects.filter(organization_id=org, session=session).aggregate(
            checked=Count("root_check", distinct=True),
            by_others=Count("root_check", distinct=True, filter=~Q(actor_user=user)),
        )
        rows.append(
            {
                "vehicle": session.vehicle.display_name,
                "check": session.checklist_version.template.label,
                "checked": counts["checked"],
                "by_others": counts["by_others"],
                "last_activity_at": projection.last_activity_at,
                "url": reverse("inspection-session", args=[session.pk]),
            }
        )
    return rows


def readiness(user, now):
    from cya.attention.readiness import fleet_readiness

    return fleet_readiness(str(user.organization_id), now=now)


def due_today(picture):
    """Per vehicle: overdue, due now, due soon and done, from the readiness picture."""
    rows = []
    for vehicle in picture.vehicles:
        counts = vehicle.counts
        rows.append(
            {
                "vehicle_id": str(vehicle.vehicle_id),
                "vehicle": vehicle.display_name,
                "url": reverse("inspection-vehicle", args=[vehicle.vehicle_id]),
                "overdue": counts.get("OVERDUE", 0) + counts.get("MISSED", 0),
                "due": counts.get("DUE", 0),
                "soon": counts.get("CURRENT", 0),
                "done": counts.get("PASSED", 0),
            }
        )
    return {"rows": rows, "truncated": picture.truncated}


def problems(user):
    from cya.deficiencies.models import DeficiencyProjection
    from cya.deficiencies.transitions import ACTIVE_STATUSES
    from cya.inspections.workflow_views import STATUS_LABELS
    from cya.shell.home import MAX_PROBLEMS

    found = DeficiencyProjection.objects.filter(
        organization_id=user.organization_id,
        deficiency__vehicle_id__isnull=False,
        status__in=ACTIVE_STATUSES,
    )
    total = found.count()
    rows = [
        {
            "summary": row.deficiency.summary,
            "vehicle": row.deficiency.vehicle.display_name,
            "status": STATUS_LABELS.get(row.status, row.status),
            "severity": row.severity_version.label,
            "url": reverse("deficiencies-detail", args=[row.deficiency_id]),
        }
        for row in found.select_related("deficiency__vehicle", "severity_version").order_by(
            "-deficiency__reported_at", "-pk"
        )[:MAX_PROBLEMS]
    ]
    return {"rows": rows, "total": total}


def expiring(user, now):
    """Seals and items expiring soon, and expired items (AEX-3, AEX-4), soonest first.

    Every user may see every vehicle (see cya/shell/home.py), so everyone sees all of them.
    A warning only informs; it never changes a seal or readiness (AEX-3).
    """
    from cya.seals.expiry import warnings
    from cya.shell.home import MAX_EXPIRING

    found = warnings(str(user.organization_id), at=now)
    rows = [
        {
            "vehicle_id": entry["vehicle_id"],
            "vehicle": entry["vehicle"],
            "what": entry["item"] if entry["what"] == "item" else entry["subject"],
            "where": entry["subject"] if entry["what"] == "item" else None,
            "seal": entry["what"] == "seal",
            # A calendar date, not an instant: its ISO text is valid <time> content (no zone).
            "expires_on": entry["expires_on"].isoformat(),
            "days_left": entry["days_left"],
            "interval": entry["interval"],
            "expired": entry["expired"],
            "url": reverse(
                "inspection-vehicle-seals" if entry["seal_id"] else "inspection-vehicle",
                args=[entry["vehicle_id"]],
            ),
        }
        for entry in found
    ]
    return {"rows": rows[:MAX_EXPIRING], "total": len(rows), "all_rows": rows}


def last_check(user):
    from cya.checks.models import CheckRecord

    record = (
        CheckRecord.objects.filter(
            organization_id=user.organization_id,
            actor_user=user,
            vehicle_id__isnull=False,
        )
        .select_related("vehicle")
        .order_by("-recorded_at", "-pk")
        .first()
    )
    if record is None:
        return None
    return {"vehicle": record.vehicle.display_name, "at": record.recorded_at}


def supervisor(user, picture):
    """Tiles, the vehicles table and the Needs-you list for Supervisors and Administrators."""
    from cya.checklists.models import Vehicle
    from cya.deficiencies.models import DeficiencyProjection
    from cya.deficiencies.transitions import ACTIVE_STATUSES, PENDING_VERIFICATION
    from cya.inspections.views import STATUS_LABELS as VEHICLE_STATUS
    from cya.operations.service import pending_requests
    from cya.shell.home import MAX_REQUESTS

    org = user.organization_id
    # The readiness picture lists at most VEHICLE_LIMIT vehicles; the fleet total is counted.
    fleet = Vehicle.objects.filter(organization_id=org, active=True).count()
    active = DeficiencyProjection.objects.filter(
        organization_id=org,
        deficiency__vehicle_id__isnull=False,
        status__in=ACTIVE_STATUSES,
    )
    counts = active.aggregate(
        open=Count("pk"),
        verifying=Count("pk", filter=Q(status=PENDING_VERIFICATION)),
        unassigned=Count("pk", filter=Q(assignee__isnull=True)),
    )
    per_vehicle = {
        str(vehicle_id): n
        for vehicle_id, n in active.values("deficiency__vehicle_id")
        .annotate(n=Count("pk"))
        .values_list("deficiency__vehicle_id", "n")
    }
    pending = pending_requests(str(org))
    vehicles = []
    ready = checked = owed = 0
    for vehicle in picture.vehicles:
        ready += vehicle.status == "IN_SERVICE"
        checked += vehicle.progress.get("checked", 0)
        owed += vehicle.progress.get("owed", 0)
        vehicles.append(
            {
                "vehicle_id": str(vehicle.vehicle_id),
                "vehicle": vehicle.display_name,
                "url": reverse("status-vehicle", args=[vehicle.vehicle_id]),
                "status": vehicle.status,
                "status_label": VEHICLE_STATUS.get(vehicle.status, vehicle.status),
                "checked": vehicle.progress.get("checked", 0),
                "owed": vehicle.progress.get("owed", 0),
                "overdue": vehicle.counts.get("OVERDUE", 0) + vehicle.counts.get("MISSED", 0),
                "problems": per_vehicle.get(str(vehicle.vehicle_id), 0),
            }
        )
    requests = [
        {
            "vehicle": row["vehicle"],
            "requested": VEHICLE_STATUS.get(row["requested_status"], row["requested_status"]),
            "url": reverse("status-vehicle", args=[row["vehicle_id"]]),
        }
        for row in pending["requests"][:MAX_REQUESTS]
    ]
    return {
        "tiles": {
            "ready": ready,
            "listed": len(picture.vehicles),
            "fleet": fleet,
            "partial": picture.truncated,
            "checked": checked,
            "owed": owed,
            "open_problems": counts["open"],
            "for_you": len(pending["requests"]) + counts["verifying"] + counts["unassigned"],
        },
        "vehicles": vehicles,
        "truncated": picture.truncated,
        "requests": requests,
        "requests_total": len(pending["requests"]),
        "verifying": counts["verifying"],
        "unassigned": counts["unassigned"],
    }


def open_problem_count(user):
    """Active problems in the user's organization: the query behind the Problems tab badge.

    Core's open_problem_count (cya/shell/home.py) turns a database failure into None.
    """
    from cya.deficiencies.models import DeficiencyProjection
    from cya.deficiencies.transitions import ACTIVE_STATUSES

    return DeficiencyProjection.objects.filter(
        organization_id=user.organization_id,
        deficiency__vehicle_id__isnull=False,
        status__in=ACTIVE_STATUSES,
    ).count()


def mine(user, now):
    """The user's own assignment, for Home's "your truck" section (SPEC 15.4 ASG-7)."""
    from cya.operations import crew_views

    return crew_views.mine(user, now)


def vehicle_choices(user):
    from cya.operations import crew_views

    return crew_views.vehicle_choices(user)


def zone_of(user):
    from cya.operations import crew_views

    return crew_views.zone_of(user)


def message_for(request, user):
    """(saved text, error text) for a page a crew form returned to."""
    from cya.operations import crew_views

    return crew_views.message_for(request, user)
