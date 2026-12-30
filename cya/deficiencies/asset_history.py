"""The problems of assets as they were at a moment, for a report (SPEC RPT-12, REG-6, issue #844).

An authoritative read for a page that has checked who asks. Each problem is replayed from its
events, because the projection knows only the present.
"""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime

from cya.deficiencies.deadlines import deadline_state, is_overdue
from cya.deficiencies.models import Deficiency, DeficiencyEvent
from cya.deficiencies.transitions import ACTIVE_STATUSES
from cya.obligations.asset_due import left_of


@dataclass(frozen=True)
class AssetProblem:
    id: str
    asset_id: str
    item_id: str | None
    version_id: str | None
    summary: str
    category: str
    severity: str
    status: str
    overdue: bool
    reported_at: datetime
    reporter_name: str
    assignee_name: str
    deadline: datetime | None
    corrected_at: datetime | None
    closed_at: datetime | None


def asset_problems(organization_id, at, *, limit, asset_ids=None, since=None, until=None):
    """[AssetProblem], the newest first.

    More than ``limit`` stored rows, the problems and their events together, raise
    ``asset_due.TooManyRows``. ``since`` and ``until`` (before it) are about when it was reported.
    """
    rows = Deficiency.all_subjects.filter(
        organization_id=organization_id, asset_id__isnull=False, recorded_at__lte=at
    )
    if asset_ids is not None:
        rows = rows.filter(asset_id__in=asset_ids)
    if since is not None:
        rows = rows.filter(reported_at__gte=since)
    if until is not None:
        rows = rows.filter(reported_at__lt=until)
    limit = left_of(limit, rows)
    rows = list(
        rows.select_related("category_version", "severity_version", "reporter").order_by(
            "-reported_at", "-id"
        )
    )
    stored = DeficiencyEvent.objects.filter(
        organization_id=organization_id,
        deficiency_id__in=[row.pk for row in rows],
        recorded_at__lte=at,
    )
    left_of(limit, stored)
    events = defaultdict(list)
    for event in stored.select_related("severity_version", "assignee").order_by("sequence"):
        events[event.deficiency_id].append(event)
    return [_at(row, events[row.pk], at) for row in rows]


def _at(row, events, at):
    status, severity, assignee = "OPEN", row.severity_version, None
    corrected_at = closed_at = None
    for event in events:
        if event.severity_version_id is not None:
            severity = event.severity_version
        if event.assignee_id is not None:
            assignee = event.assignee
        if event.to_status is not None and event.to_status != status:
            status = event.to_status
            closed_at = None if status in ACTIVE_STATUSES else event.recorded_at
        if event.event_type == "CORRECTION_RECORDED":
            corrected_at = event.recorded_at
        elif status in ("OPEN", "IN_PROGRESS", "AWAITING_EXTERNAL_DEPENDENCY"):
            corrected_at = None  # Reopened, or back to work after a failed verification.
    deadline = deadline_state(events)["governing_deadline"]
    return AssetProblem(
        str(row.pk),
        str(row.asset_id),
        row.asset_item_id and str(row.asset_item_id),
        row.asset_item_version_id and str(row.asset_item_version_id),
        row.summary,
        row.category_version.label,
        severity.label,
        status,
        is_overdue(deadline, status, at),
        row.reported_at,
        row.reporter.display_name,
        assignee.display_name if assignee else "",
        deadline,
        corrected_at,
        closed_at,
    )
