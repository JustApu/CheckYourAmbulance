"""Inspection search (RPT-1, issue #485): the agency's inspections, filtered and paged.

`/inspection/search/` lists inspection sessions and paper-entry batches, newest first. Every
filter is a GET parameter, so a bookmark keeps it. Owner decisions on the issue (2026-12-08):
the "Only mine" / "Everyone's" toggle starts on Only mine for every role; Everyone's is any
inspection of the agency; the dates start at the last 14 days, read as local calendar days in
the agency's station zone.

A session's status is folded from its authoritative events (and its latest check), never read
from SessionProjection, which is a cache. The folds are batched: one query reads the events of
every scanned session. At most MAX_SCAN candidates are read, with every filter but the status
applied in SQL; the status filter and the pages are applied to those in Python, and the page
says when the scan hit its bound. Nothing here writes.
"""

import re
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.core.paginator import Paginator
from django.db.models import OuterRef, Subquery
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from cya.authorization.backend import canonical_id
from cya.checklists.models import ChecklistTemplate, Vehicle
from cya.checks.models import CheckRecord
from cya.inspections.models import InspectionSession, SessionEvent, SessionParticipant
from cya.inspections.projections import deadline_passed, fold_session, is_expired, resume_deadline
from cya.inspections.views import MAX_VEHICLES, STATE_LABELS, _authorized
from cya.paper.models import PaperEntryBatch, PaperEntryInvalidationEvent, PaperEntryPerformer

PAGE_SIZE = 25
MAX_SCAN = 500  # candidate inspections read per search, both kinds together
MAX_CHECKLISTS = 200  # checklist choices the form offers
MAX_SPAN_DAYS = 366
DEFAULT_DAYS = 14  # owner decision 2026-12-08: as the vehicle page's 14-day list (#441)
PARAMETER_LIMIT = 100
FILTER_FIELDS = ("who", "vehicle", "checklist", "status", "from", "to")
WHO_CHOICES = (("mine", "Only mine"), ("everyone", "Everyone's"))
STATUS_LABELS = {
    "in_progress": "In progress",
    "completed": STATE_LABELS["CLOSED"],
    "incomplete": STATE_LABELS["INCOMPLETE"],
    "past_deadline": "Incomplete, cannot be resumed",
    "paper": "Entered from paper",
    "unavailable": "Unavailable",
}
STATUS_CHOICES = (
    ("in_progress", "In progress"),
    ("completed", "Completed (closed)"),
    ("incomplete", "Incomplete"),
    ("past_deadline", "Incomplete, cannot be resumed"),
    ("paper", "Entered from paper"),
)
DATE_SHAPE = re.compile(r"\d{4}-\d{2}-\d{2}")
INVALID_PAGE = "That results-page link was invalid. Showing the first page instead."


def _session_status(state, now):
    """The search status of a folded session (labels as on the vehicle page)."""
    if state.state == "OPEN" and not is_expired(state, now):
        return "in_progress"
    if state.state == "CLOSED":
        return "completed"
    # INCOMPLETE, or OPEN past its end instant (the closing job has not run yet).
    return "past_deadline" if deadline_passed(state, now) else "incomplete"


def _local_day(value):
    if not DATE_SHAPE.fullmatch(value):
        raise ValueError
    return date.fromisoformat(value)


def _start_of(day, zone):
    """The instant a local calendar day starts, in UTC (zoneinfo handles a DST change day)."""
    return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(UTC)


def _parse(request, user, zone, now):
    """(values for the form, the SQL-side filters, errors)."""
    raw, errors = {}, []
    for field in FILTER_FIELDS:
        supplied = request.GET.getlist(field)
        if len(supplied) > 1:
            errors.append("A filter was supplied more than once. Remove the duplicate and retry.")
            raw[field] = ""
            continue
        value = supplied[0].strip() if supplied else ""
        if len(value) > PARAMETER_LIMIT:
            errors.append(f"Filter text is limited to {PARAMETER_LIMIT} characters.")
            value = ""
        raw[field] = value

    today = now.astimezone(zone).date()
    values = {
        "who": raw["who"] or "mine",
        "vehicle": raw["vehicle"],
        "checklist": raw["checklist"],
        "status": raw["status"],
        "from": raw["from"] or (today - timedelta(days=DEFAULT_DAYS - 1)).isoformat(),
        "to": raw["to"] or today.isoformat(),
    }
    chosen = {"vehicle": None, "checklist": None, "first": None, "last": None}
    if values["who"] not in dict(WHO_CHOICES):
        errors.append("Choose Only mine or Everyone's.")
    if values["status"] and values["status"] not in dict(STATUS_CHOICES):
        errors.append("Choose a status from the list.")
    if values["vehicle"]:
        try:
            vehicle_id = canonical_id(values["vehicle"])
        except ValueError:
            vehicle_id = None
        if vehicle_id is None or not (
            Vehicle.objects.filter(organization_id=user.organization_id, pk=vehicle_id).exists()
        ):
            errors.append("Choose a vehicle from the list.")
        else:
            chosen["vehicle"] = vehicle_id
    if values["checklist"]:
        try:
            template_id = canonical_id(values["checklist"])
        except ValueError:
            template_id = None
        if template_id is None or not (
            ChecklistTemplate.objects.filter(
                organization_id=user.organization_id, pk=template_id
            ).exists()
        ):
            errors.append("Choose a checklist from the list.")
        else:
            chosen["checklist"] = template_id
    for field, label in (("from", "From"), ("to", "Through")):
        try:
            chosen["first" if field == "from" else "last"] = _local_day(values[field])
        except ValueError:
            errors.append(f"{label} must be a date written as YYYY-MM-DD.")
    first, last = chosen["first"], chosen["last"]
    if first and last:
        if first > last:
            errors.append("The From date must not be after the Through date.")
        elif (last - first).days + 1 > MAX_SPAN_DAYS:
            errors.append(f"Search at most {MAX_SPAN_DAYS} days at a time.")
    return values, chosen, errors


def _candidates(user, zone, values, chosen):
    """(newest-first candidates of both kinds, at most MAX_SCAN; whether the scan was bounded).

    One bound for both kinds together: a first query reads only the (instant, id) keys of the
    newest MAX_SCAN + 1 matches across both kinds (a UNION ALL when both are searched), and only
    the first MAX_SCAN of those are then loaded as objects, so no search loads more than
    MAX_SCAN inspections.
    """
    org = user.organization_id
    start = _start_of(chosen["first"], zone)
    end = _start_of(chosen["last"] + timedelta(days=1), zone)
    status = values["status"]
    keyed = []
    sessions = batches = None
    if status != "paper":
        sessions = InspectionSession.objects.filter(
            organization_id=org, opened_at__gte=start, opened_at__lt=end
        )
        if values["who"] == "mine":
            sessions = sessions.filter(
                pk__in=SessionParticipant.objects.filter(organization_id=org, user=user).values(
                    "session_id"
                )
            )
        if chosen["vehicle"]:
            sessions = sessions.filter(vehicle_id=chosen["vehicle"])
        if chosen["checklist"]:
            sessions = sessions.filter(checklist_version__template_id=chosen["checklist"])
        keyed.append(sessions.order_by().values_list("opened_at", "id"))
    if status in ("", "paper"):
        batches = PaperEntryBatch.objects.filter(
            organization_id=org, performed_at__gte=start, performed_at__lt=end
        )
        if values["who"] == "mine":
            batches = batches.filter(
                pk__in=PaperEntryPerformer.objects.filter(
                    organization_id=org, performer=user
                ).values("batch_id")
            )
        if chosen["vehicle"]:
            batches = batches.filter(vehicle_id=chosen["vehicle"])
        if chosen["checklist"]:
            batches = batches.filter(checklist_version__template_id=chosen["checklist"])
        keyed.append(batches.order_by().values_list("performed_at", "id"))
    keys = keyed[0] if len(keyed) == 1 else keyed[0].union(keyed[1], all=True)
    first_column = "opened_at" if sessions is not None else "performed_at"
    keys = list(keys.order_by(f"-{first_column}", "-id")[: MAX_SCAN + 1])
    bounded = len(keys) > MAX_SCAN
    wanted = [pk for _at, pk in keys[:MAX_SCAN]]
    rows = []
    if sessions is not None and wanted:
        last_check = CheckRecord.objects.filter(session=OuterRef("pk")).order_by(
            "-recorded_at", "-id"
        )
        rows += [
            ("session", s.opened_at, str(s.pk), s)
            for s in InspectionSession.objects.filter(organization_id=org, pk__in=wanted)
            .select_related("vehicle", "checklist_version__template")
            .annotate(
                last_check_at=Subquery(last_check.values("recorded_at")[:1]),
                last_check_command=Subquery(last_check.values("command_id")[:1]),
            )
        ]
    if batches is not None and wanted:
        rows += [
            ("paper", b.performed_at, str(b.pk), b)
            for b in PaperEntryBatch.objects.filter(
                organization_id=org, pk__in=wanted
            ).select_related("vehicle", "checklist_version__template")
        ]
    rows.sort(key=lambda row: (row[1], row[2]), reverse=True)
    return rows, bounded


def _session_statuses(sessions, now):
    """{session id: status code}, folding every session from one read of their events."""
    ids = [s.pk for s in sessions]
    events = defaultdict(list)
    for event in SessionEvent.objects.filter(session_id__in=ids).order_by("session_id", "sequence"):
        events[event.session_id].append(event)
    statuses = {}
    for session in sessions:
        latest = (
            (session.last_check_at, session.last_check_command)
            if session.last_check_at is not None
            else None
        )
        try:
            state = fold_session(
                events.get(session.pk, []), latest, deadline=resume_deadline(session)
            )
        except ValueError:
            statuses[session.pk] = "unavailable"
        else:
            statuses[session.pk] = _session_status(state, now)
    return statuses


def _rows(user, candidates, values, now):
    sessions = [found for kind, _at, _id, found in candidates if kind == "session"]
    batches = [found for kind, _at, _id, found in candidates if kind == "paper"]
    statuses = _session_statuses(sessions, now) if sessions else {}
    if values["who"] == "mine":
        participant = {s.pk for s in sessions}
    elif sessions:
        participant = set(
            SessionParticipant.objects.filter(
                user=user, session_id__in=[s.pk for s in sessions]
            ).values_list("session_id", flat=True)
        )
    else:
        participant = set()
    invalidated = (
        set(
            PaperEntryInvalidationEvent.objects.filter(
                batch_id__in=[b.pk for b in batches]
            ).values_list("batch_id", flat=True)
        )
        if batches
        else set()
    )
    rows = []
    for kind, at, row_id, found in candidates:
        if kind == "session":
            status = statuses[found.pk]
            label = STATUS_LABELS[status]
            url = (
                reverse("inspection-session", args=[found.pk]) if found.pk in participant else None
            )
            kind_label = "Inspection"
        else:
            status = "paper"
            label = "Entered from paper"
            if found.pk in invalidated:
                label += ", invalidated"
            # Only the batch's entry actor may open it (cya.paper.readers.own_batch).
            url = (
                reverse("inspection-paper-entry", args=[found.pk])
                if str(found.actor_user_id) == str(user.pk)
                else None
            )
            kind_label = "Paper entry"
        if values["status"] and status != values["status"]:
            continue
        rows.append(
            {
                "id": row_id,
                "kind": kind,
                "kind_label": kind_label,
                "at": at,
                "vehicle": found.vehicle.display_name,
                "checklist": found.checklist_version.template.label,
                "status": status,
                "status_label": label,
                "url": url,
            }
        )
    return rows


def _page(request, rows, query):
    supplied = request.GET.getlist("page")
    requested, error = 1, ""
    if len(supplied) > 1:
        error = INVALID_PAGE
    elif supplied:
        try:
            requested = int(supplied[0])
        except ValueError:
            requested = 0
        if requested < 1:
            requested, error = 1, INVALID_PAGE
    paginator = Paginator(rows, PAGE_SIZE)
    if requested > paginator.num_pages:
        requested = paginator.num_pages
        error = "That results-page link was out of range. Showing the last page instead."
    page = paginator.page(requested)

    def url(number):
        return f"{request.path}?{urlencode({**query, 'page': number})}"

    return {
        "rows": list(page.object_list),
        "total": paginator.count,
        "number": page.number,
        "pages": paginator.num_pages,
        "previous_url": url(page.previous_page_number()) if page.has_previous() else None,
        "next_url": url(page.next_page_number()) if page.has_next() else None,
        "page_error": error,
    }


def _choices(user):
    # Inactive vehicles stay searchable: their inspections are still the agency's records.
    vehicles = [
        (str(pk), name if active else f"{name} (inactive)")
        for pk, name, active in Vehicle.objects.filter(organization_id=user.organization_id)
        .order_by("-active", "display_name", "pk")
        .values_list("pk", "display_name", "active")[:MAX_VEHICLES]
    ]
    checklists = []
    for template in (
        ChecklistTemplate.objects.filter(organization_id=user.organization_id)
        .select_related("vehicle")
        .order_by("label", "pk")[:MAX_CHECKLISTS]
    ):
        # Each vehicle has its own checklists, often with the same label (SPEC 5.0.0 CHK-1).
        label = template.label
        if template.vehicle is not None:
            label = f"{label} ({template.vehicle.display_name})"
        if not template.active:
            label += " (inactive)"
        checklists.append((str(template.pk), label))
    return vehicles, checklists


@never_cache
@require_GET
def search(request):
    user, refusal = _authorized(request)
    if refusal:
        return refusal
    now = timezone.now()
    zone = ZoneInfo(user.organization.station_zone)
    values, chosen, errors = _parse(request, user, zone, now)
    query = {field: values[field] for field in FILTER_FIELDS if values[field]}
    page, limited = None, False
    if not errors:
        candidates, limited = _candidates(user, zone, values, chosen)
        page = _page(request, _rows(user, candidates, values, now), query)
    vehicles, checklists = _choices(user)
    context = {
        "title": "Inspection search",
        "filters": values,
        "filter_errors": errors,
        "who_choices": WHO_CHOICES,
        "status_choices": STATUS_CHOICES,
        "vehicle_choices": vehicles,
        "checklist_choices": checklists,
        "page": page,
        "limited": limited,
        "max_scan": MAX_SCAN,
        "filter_submitted": any(field in request.GET for field in FILTER_FIELDS),
    }
    return render(request, "inspections/search.html", context)
