"""Crew inspection pages (issue 85 (https://github.com/JustApu/CheckYourAmbulance-archive/issues/85)): vehicle list, vehicle start/join/reopen, session checklist.

The pages are server-rendered shells around data the server already authorized; the checklist
screen then calls the JSON endpoints (checks, odometer, sessions, view preferences) from
`inspections/checklist.js`. Hiding a control is a convenience only: every endpoint enforces
roles, participation and organization scope again (SPEC 3.2). A session the signed-in user did
not join answers exactly like one that does not exist.
"""

import logging
from datetime import timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.db import DatabaseError
from django.db.models import F, OuterRef, Subquery
from django.db.models.functions import Coalesce, Greatest
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.gzip import gzip_page
from django.views.decorators.http import require_GET

from cya.accounts.returns import sign_in_redirect
from cya.attention import preferences
from cya.attention.checklist import vehicle_checklist
from cya.authorization.backend import canonical_id
from cya.checklists.models import ChecklistTemplate, Vehicle
from cya.checks.models import CheckRecord
from cya.inspections import item_search, printable
from cya.inspections.models import (
    InspectionSession,
    SessionEvent,
    SessionParticipant,
)
from cya.inspections.projections import INACTIVITY, current_state, deadline_passed, is_expired
from cya.inspections.workflows import report_options
from cya.obligations.requirements import bound_template_ids
from cya.odometer.models import OdometerEntry
from cya.operations.status import status_at
from cya.shell import navigation
from cya.shell.views import deny_section

logger = logging.getLogger(__name__)

MAX_VEHICLES = 200
MAX_SESSIONS = 20
MAX_SESSION_SCAN = 200  # the user's own sessions read to fill the ended rows
RECENT_SESSION_DAYS = 14  # issue #441: as recent paper entries (RECENT_PAPER_DAYS)
STATUS_LABELS = {
    "IN_SERVICE": "In Service",
    "LIMITED_SERVICE": "Limited Service",
    "OUT_OF_SERVICE": "Out of Service",
}
STATE_LABELS = {"OPEN": "Open", "INCOMPLETE": "Incomplete", "CLOSED": "Closed"}


def _authorized(request, section_key="inspection", background=False):
    """(user, None) for a permitted user, else (None, the redirect or refusal to return).

    background marks a route a page script re-reads with fetch (issue 37). Without a session it
    answers 401 instead of redirecting: fetch would follow a redirect to /auth/login/, so an open
    tab whose session expired would start sign-in by itself and count against the sign-in rate
    limit (issue 26). Full-page navigations keep the redirect; a role refusal stays 403.
    """
    user = request.cya_user
    if user is None:
        if background:
            return None, signed_out()
        return None, sign_in_redirect(request)
    section = navigation.section_by_key(section_key)
    roles = navigation.roles_for(user)
    if not section.roles & roles:
        return None, deny_section(request, user, roles, "VIEW_" + section.key.upper())
    return user, None


def signed_out():
    """The 401 a background re-read gets without a session, in the API's refusal shape."""
    response = JsonResponse(
        {"status": "REJECTED", "code": "AUTHENTICATION_REQUIRED", "field_errors": []}, status=401
    )
    response["Cache-Control"] = "no-store"
    return response


def _vehicle(user, vehicle_id):
    try:
        vehicle_id = canonical_id(vehicle_id)
    except ValueError:
        raise Http404 from None
    vehicle = Vehicle.objects.filter(
        organization_id=user.organization_id, pk=vehicle_id, active=True
    ).first()
    if vehicle is None:
        raise Http404
    return vehicle


def _status(user, vehicle, instant):
    event = status_at(user.organization_id, vehicle.pk, instant)
    code = event.status if event else "IN_SERVICE"
    return {
        "code": code,
        "label": STATUS_LABELS.get(code, code),
        "restrictions": event.restrictions if event else None,
    }


@never_cache
@require_GET
def vehicles(request):
    user, refusal = _authorized(request)
    if refusal:
        return refusal
    now = timezone.now()
    found = Vehicle.objects.filter(organization_id=user.organization_id, active=True).order_by(
        "display_name", "pk"
    )[:MAX_VEHICLES]
    rows = [
        {
            "name": vehicle.display_name,
            "number": vehicle.number,
            "url": reverse("inspection-vehicle", args=[vehicle.pk]),
            "status": _status(user, vehicle, now),
        }
        for vehicle in found
    ]
    return render(request, "inspections/vehicles.html", {"title": "Inspection", "vehicles": rows})


def _templates(user, vehicle, instant):
    ids = bound_template_ids(str(user.organization_id), str(vehicle.pk), instant)
    found = ChecklistTemplate.objects.filter(
        organization_id=user.organization_id, pk__in=ids, active=True
    ).order_by("label", "pk")
    # own: the vehicle's own checklist, the only kind a paper-entry batch can name (Part B1).
    return [
        {"id": str(t.pk), "label": t.label, "own": str(t.vehicle_id or "") == str(vehicle.pk)}
        for t in found
    ]


def _session_rows(user, vehicle, instant):
    """(rows, older): open sessions, and the user's own recent ended ones (issue #441).

    Listed: sessions in progress, which anyone may join; the user's own ended sessions still
    resumable (before their resume deadline, SES-8); and the user's own sessions that ended in
    the last RECENT_SESSION_DAYS days. A session ends at its END event, or at its end instant E
    when it expired and the closing job has not run yet. END is not activity (SES-1), so the
    last activity can be up to six hours before the end. There is at most one session in
    progress per checklist (SES-7).

    The cap (owner decision on PR #442): every session in progress is listed; the user's own
    sessions that ended most recently fill the remaining rows up to MAX_SESSIONS. So the list is
    longer than MAX_SESSIONS only when more than MAX_SESSIONS sessions are in progress. older
    is True when one of the user's own ended sessions was left out for being older (past
    their deadline they are history, not work), "limited" when the scan stopped at
    MAX_SESSION_SCAN before it could show the unread sessions do not matter, and False
    otherwise.
    """
    sessions = InspectionSession.objects.filter(
        organization_id=user.organization_id, vehicle=vehicle
    ).select_related("checklist_version__template")
    order = ("-opened_at", "-pk")
    # Each session's latest moment from the authoritative records only (the projection is a
    # cache, Codex 2026-12-06): its latest event or check.
    last_event = (
        SessionEvent.objects.filter(session=OuterRef("pk"))
        .order_by("-effective_at")
        .values("effective_at")[:1]
    )
    last_check = (
        CheckRecord.objects.filter(session=OuterRef("pk"))
        .order_by("-recorded_at")
        .values("recorded_at")[:1]
    )
    sessions = sessions.annotate(
        last_event=Subquery(last_event), last_check=Subquery(last_check)
    ).annotate(latest=Greatest("last_event", Coalesce("last_check", "last_event")))
    # Sessions in progress: one still Open ends at E = min(A + INACTIVITY, R*) > instant, with A
    # its latest activity (an event or check), so its latest moment is after instant -
    # INACTIVITY. Every such session is read, and current_state below decides.
    candidates = list(sessions.filter(latest__gt=instant - INACTIVITY).order_by(*order))
    # The user's participation is read only for these candidates; the user's own sessions
    # below are a subquery, so a long history is never loaded (Codex 2026-12-06).
    mine = set(
        SessionParticipant.objects.filter(
            user=user, session_id__in=[session.pk for session in candidates]
        ).values_list("session_id", flat=True)
    )
    in_progress, older = [], False
    states = {}
    for session in candidates:
        state = states[session.pk] = current_state(session)
        if state.state == "OPEN" and not is_expired(state, instant):
            in_progress.append(_session_row(session, state, "OPEN", session.pk in mine, False))
    room = MAX_SESSIONS - len(in_progress)
    recent_from = instant - timedelta(days=RECENT_SESSION_DAYS)
    # The user's own sessions that ended most recently fill the room (Codex 2026-12-06: a
    # session reopened and ended again is recent by its latest END, not by when it opened).
    # Bound, from the authoritative records only (the projection is a cache): a session ends no
    # later than its latest event or check plus INACTIVITY, because an END is itself an event and
    # an expired session ends at E = min(A + 6 h, R*) with A its latest activity. Reading the
    # sessions by that latest moment, newest first, can stop once no unread session can have
    # ended after the rows already kept. At most MAX_SESSION_SCAN are read.
    own = sessions.filter(
        pk__in=SessionParticipant.objects.filter(session__vehicle=vehicle, user=user).values(
            "session_id"
        )
    ).order_by(F("latest").desc(nulls_last=True), *order)
    kept = []  # (ended_at, row)
    for scanned, session in enumerate(own.iterator(chunk_size=MAX_SESSIONS)):
        if room <= 0:
            break
        if len(kept) >= room and session.latest is not None:
            cutoff = sorted((ended_at for ended_at, _row in kept), reverse=True)[room - 1]
            if session.latest + INACTIVITY < cutoff:
                break
        if scanned >= MAX_SESSION_SCAN:
            # The bound above has not proved that the unread sessions cannot matter, and they
            # were not seen to be older than 14 days: say only that some are not listed
            # (Codex 2026-12-06).
            older = "limited"
            break
        state = states.get(session.pk) or current_state(session)
        if state.state == "OPEN" and not is_expired(state, instant):
            continue  # in progress: listed above
        shown = "INCOMPLETE" if state.state == "OPEN" else state.state
        resumable = not deadline_passed(state, instant)
        ended_at = state.ends_at if state.state == "OPEN" else state.ended_at
        if not resumable and ended_at < recent_from:
            older = True
            continue
        kept.append((ended_at, _session_row(session, state, shown, True, resumable)))
    if older is False:
        # The scan may stop before it reaches an older session (Codex 2026-12-06). One that
        # ended over RECENT_SESSION_DAYS ago has its latest moment before recent_from -
        # INACTIVITY; the newest such session is read, and the note is shown only if it can no
        # longer be resumed. One row is enough: R = opened_at + resume_limit_hours, at most 24 h
        # (MAX_RESUME_LIMIT_HOURS, a database check), and opened_at <= latest, so for such a
        # session R < instant - 14 d - 6 h + 24 h < instant. It and every older one are past
        # their deadline; deadline_passed below is only a guard.
        probe = own.filter(latest__lt=recent_from - INACTIVITY).first()
        if probe is not None and deadline_passed(current_state(probe), instant):
            older = True
    kept.sort(key=lambda pair: (pair[0], pair[1]["id"]), reverse=True)
    ended = [row for _ended_at, row in kept[: max(room, 0)]]
    # Shown newest opened first, as each row says when it was opened.
    rows = in_progress + ended
    rows.sort(key=lambda row: (row["opened_at"], row["id"]), reverse=True)
    return rows, older


def _session_row(session, state, shown, participant, resumable):
    return {
        "id": str(session.pk),
        "state": shown,
        "state_label": (
            "Incomplete, cannot be resumed"
            if shown == "INCOMPLETE" and not resumable
            else STATE_LABELS[shown]
        ),
        "template_id": str(session.checklist_version.template_id),
        "template_label": session.checklist_version.template.label,
        "template_active": session.checklist_version.template.active,
        "opened_at": session.opened_at,
        "participant": participant,
        "url": reverse("inspection-session", args=[session.pk]) if participant else None,
        # SES-8, SES-9: an ended session may be resumed only before its deadline R*.
        "resume_until": state.resume_deadline_at,
        "resumable": resumable,
    }


def _checklists(templates, sessions):
    """One entry per vehicle checklist: start it, join or continue its session, or resume.

    Each vehicle checklist has at most one session in progress (SPEC 6.3 SES-7). Starting it
    joins that session, so the entry offers Join (or Continue to a participant) instead of Start.
    The command joins the newest in-progress session; sessions is newest first, with the same
    effective state. A participant's incomplete session is offered for resuming only before its
    resume deadline (SES-8) and while none of its checklist is in progress (SES-3). A checklist
    no longer bound is listed only while it has a session in progress, which anyone may still
    join if the checklist is active.
    """
    entries = {
        t["id"]: {
            "id": t["id"],
            "label": t["label"],
            "bound": True,
            "joinable": True,
            "paper": t["own"],
        }
        for t in templates
    }
    for row in sessions:
        if row["state"] == "OPEN" and row["template_id"] not in entries:
            entries[row["template_id"]] = {
                "id": row["template_id"],
                "label": row["template_label"],
                "bound": False,
                "joinable": row["template_active"],
                "paper": False,
            }
    for entry in entries.values():
        mine = [row for row in sessions if row["template_id"] == entry["id"]]
        entry["in_progress"] = next((row for row in mine if row["state"] == "OPEN"), None)
        entry["resume"] = next(
            (
                row
                for row in mine
                if row["participant"] and row["state"] == "INCOMPLETE" and row["resumable"]
            ),
            None,
        )
        # The list below links a session once: not again when the entry above already does.
        for row in (entry["in_progress"], entry["resume"]):
            if row is not None and row["participant"]:
                row["featured"] = True
    return list(entries.values())


RECENT_PAPER_DAYS, RECENT_PAPER_LIMIT = 14, 5


def _paper_entries(user, vehicle, instant):
    """(may enter paper records, the user's own recent batches on the vehicle) (REC-5).

    The batches are the user's own (only their entry actor adds records, Part B2), entered in
    the last RECENT_PAPER_DAYS days and not invalidated, newest first, at most
    RECENT_PAPER_LIMIT, so a crew member can continue copying a sheet.
    """
    from cya.inspections.paper_views import paper_permissions
    from cya.paper.readers import vehicle_batches

    own, others = paper_permissions(user)
    if not (own or others):
        return False, []
    found = vehicle_batches(
        str(user.organization_id),
        str(vehicle.pk),
        instant - timedelta(days=RECENT_PAPER_DAYS),
        limit=RECENT_PAPER_LIMIT,
        actor_id=str(user.pk),
        valid_only=True,
    )
    return True, [
        {
            "url": reverse("inspection-paper-entry", args=[batch.pk]),
            "template_label": batch.checklist_version.template.label,
            "revision": batch.checklist_version.revision,
            "performed_at": batch.performed_at,
            "recorded_at": batch.recorded_at,
        }
        for batch in found
    ]


def _older_search_url(user, vehicle, instant):
    """Inspection search for the user's own sessions on this vehicle (issue #448).

    The range is the longest search allows, ending today in station time, so it reaches the
    sessions the vehicle page leaves out; the search page can move it further back.
    """
    from cya.inspections.search_views import MAX_SPAN_DAYS  # imports this module

    today = instant.astimezone(ZoneInfo(user.organization.station_zone)).date()
    query = {
        "who": "mine",
        "vehicle": str(vehicle.pk),
        "from": (today - timedelta(days=MAX_SPAN_DAYS - 1)).isoformat(),
        "to": today.isoformat(),
    }
    return f"{reverse('inspection-search')}?{urlencode(query)}"


@never_cache
@require_GET
def vehicle(request, vehicle_id):
    user, refusal = _authorized(request)
    if refusal:
        return refusal
    found = _vehicle(user, vehicle_id)
    now = timezone.now()
    templates = _templates(user, found, now)
    sessions, older_sessions = _session_rows(user, found, now)
    can_paper, paper_batches = _paper_entries(user, found, now)
    context = {
        "title": found.display_name,
        "vehicle": found,
        "status": _status(user, found, now),
        "templates": templates,
        "checklists": _checklists(templates, sessions),
        "sessions": sessions,
        "older_sessions": older_sessions,
        "older_search_url": _older_search_url(user, found, now) if older_sessions else None,
        "recent_session_days": RECENT_SESSION_DAYS,
        "can_paper": can_paper,
        "paper_batches": paper_batches,
        "config": {
            "vehicle_id": str(found.pk),
            "sessions_url": reverse("api-inspection-sessions"),
        },
    }
    return render(request, "inspections/vehicle.html", context)


@never_cache
@require_GET
def vehicle_print(request, vehicle_id):
    """A printable paper checklist for outages (issue #9 Part A); definitions only, no results."""
    user, refusal = _authorized(request)
    if refusal:
        return refusal
    found = _vehicle(user, vehicle_id)
    organization_id = str(user.organization_id)
    try:
        result = vehicle_checklist(organization_id, str(found.pk))
        listed = printable.versions(organization_id, result.rows)
        sealable, sealed = printable.sealable_designations(organization_id, result)
        sections, kits = printable.outage_sheet(result.rows, sealable, sealed)
        # SPEC 8.5.0 SEAL-1, CAB-9: each seal also prints its paper reseal section.
        printable.add_reseal_sections(organization_id, str(found.pk), result.as_of, sections, kits)
    except (DatabaseError, ValueError) as failure:
        # ChecklistQueryError is a ValueError; the sheet must never print a partial checklist.
        logger.error("printable checklist unavailable (%s)", type(failure).__name__)
        return render(
            request,
            "inspections/workflow_unavailable.html",
            {
                "title": "Printable checklist temporarily unavailable",
                "unavailable_content": "The printable checklist",
            },
            status=503,
        )
    context = {
        "title": f"{found.display_name} paper checklist",
        "vehicle": found,
        "as_of": result.as_of,
        "versions": listed,
        "sections": sections,
        "kits": kits,
    }
    return render(request, "inspections/vehicle_print.html", context)


def _parts(parts):
    return [{"text": p.text, "marked": p.marked} for p in parts] if parts else None


def _find_summary(vehicle, result):
    """The sentence the page announces politely when the results change (LOC-7)."""
    if result.too_short:
        return f"Type at least {item_search.MIN_QUERY} characters to find an item."
    if not result.total:
        return f"No item on {vehicle.display_name} matches your search."
    if result.more:
        return (
            f"Showing the first {len(result.results)} of {result.total} items found on "
            f"{vehicle.display_name}. Type more of the name to narrow the search."
        )
    noun = "item" if result.total == 1 else "items"
    return f"{result.total} {noun} found on {vehicle.display_name}."


@never_cache
@require_GET
def vehicle_find_item(request, vehicle_id):
    """Find where an item is kept on this vehicle (SPEC 15.4.0 §4.9 LOC-1 to LOC-5, LOC-7).

    A page, and the same answer as JSON (format=json) for the page's script, which re-reads it
    as the crew member types. It reads only and records nothing; a result is information only
    here, while the same answer on a session's page moves to that row of its checklist (LOC-6).
    Access is the vehicle page's, checked on every request (LOC-1).
    """
    as_json = request.GET.get("format") == "json"
    user, refusal = _authorized(request, background=as_json)
    if refusal:
        return refusal
    found = _vehicle(user, vehicle_id)
    text = request.GET.get("q", "")
    try:
        result = item_search.search_vehicle(user.organization_id, found.pk, text)
    except (DatabaseError, ValueError) as failure:
        logger.error("item search unavailable (%s)", type(failure).__name__)
        if as_json:
            return JsonResponse({"status": "UNAVAILABLE"}, status=503)
        return render(
            request,
            "inspections/workflow_unavailable.html",
            {
                "title": "Item search temporarily unavailable",
                "unavailable_content": "The item search",
            },
            status=503,
        )
    summary = _find_summary(found, result) if text.strip() else ""
    if as_json:
        response = JsonResponse(
            {
                "status": "OK",
                "summary": summary,
                "results": [
                    {
                        "place": _parts(r.place),
                        "kit": _parts(r.kit),
                        "instance": r.instance,
                        "item": _parts(r.item),
                        "alias": _parts(r.alias),
                        # Which checklist row it is, so a session's page can move to it (LOC-6).
                        # `place_id` and `place` are where the layout has it now; `place_ids` are
                        # every revision of that same place. A session's checklist is pinned to
                        # its start, so the page moves only to a row at the same place.
                        "target": {
                            "item_id": r.item_id,
                            "kit_id": r.kit_id,
                            "item_requirement_id": r.item_requirement_id,
                            "place_id": r.place_id,
                            "place_ids": list(r.place_ids),
                            "place": "".join(p.text for p in r.place),
                        },
                    }
                    for r in result.results
                ],
            }
        )
        return response
    context = {
        "title": f"Find an item on {found.display_name}",
        "vehicle": found,
        "query": text[: item_search.MAX_QUERY],
        "searched": bool(text.strip()),
        "result": result,
        "summary": summary,
        "config": {"find_url": reverse("inspection-vehicle-find-item", args=[found.pk])},
    }
    return render(request, "inspections/find_item.html", context)


@never_cache
@require_GET
def kit_reference(request):
    """What a complete kit contains, per checklist revision: printed once and laminated."""
    user, refusal = _authorized(request)
    if refusal:
        return refusal
    now = timezone.now()
    try:
        templates = printable.kit_reference(str(user.organization_id), now)
    except (DatabaseError, ValueError) as failure:
        logger.error("kit reference unavailable (%s)", type(failure).__name__)
        return render(
            request,
            "inspections/workflow_unavailable.html",
            {
                "title": "Kit reference temporarily unavailable",
                "unavailable_content": "The kit reference",
            },
            status=503,
        )
    context = {
        "title": "Kit reference",
        "as_of": now,
        "templates": templates,
        "page_header_css": printable.reference_page_header(templates),
    }
    return render(request, "inspections/kit_reference.html", context)


def _odometer_unit(user, vehicle):
    """The unit of the vehicle's latest reading, if any: a vehicle keeps one unit (ODO-3)."""
    return (
        OdometerEntry.objects.filter(organization_id=user.organization_id, vehicle=vehicle)
        .order_by("-recorded_at", "-pk")
        .values_list("unit", flat=True)
        .first()
    )


@never_cache
@gzip_page  # its scripts and styles are inline (issue #883)
@require_GET
def session(request, session_id):
    user, refusal = _authorized(request)
    if refusal:
        return refusal
    try:
        session_id = canonical_id(session_id)
    except ValueError:
        raise Http404 from None
    found = (
        InspectionSession.objects.select_related("vehicle", "checklist_version")
        .filter(
            organization_id=user.organization_id,
            pk=session_id,
            vehicle_id__isnull=False,
        )
        .first()
    )
    if found is None or not SessionParticipant.objects.filter(session=found, user=user).exists():
        raise Http404
    now = timezone.now()
    state = current_state(found)
    shown = "INCOMPLETE" if state.state == "OPEN" and is_expired(state, now) else state.state
    # SES-8: from its deadline R* the session is read-only for everyone; its records stay.
    past_deadline = deadline_passed(state, now)
    saved = preferences.get_preferences(str(user.organization_id), user.pk)
    template = ChecklistTemplate.objects.filter(
        organization_id=user.organization_id, pk=found.checklist_version.template_id
    ).first()
    odometer_unit = _odometer_unit(user, found.vehicle)
    config = {
        "session_id": str(found.pk),
        "user_id": str(user.pk),
        "vehicle_id": str(found.vehicle_id),
        "time_zone": user.organization.station_zone,
        "checklist_version_id": str(found.checklist_version_id),
        "state": shown,
        "resume_deadline_at": state.resume_deadline_at.isoformat(),
        "past_deadline": past_deadline,
        "view": saved["preferred_view"],
        "needs_attention_only": saved["needs_attention_only"],
        "odometer_unit": odometer_unit,
        "urls": {
            "checklist": reverse("api-vehicle-checklist", args=[found.vehicle_id]),
            "checks": reverse("api-checks"),
            "odometer": reverse("api-odometer-entries"),
            "preferences": reverse("api-view-preferences"),
            "reopen": reverse("api-inspection-session-reopen", args=[found.pk]),
            "end": reverse("api-inspection-session-end", args=[found.pk]),
            "vehicle": reverse("inspection-vehicle", args=[found.vehicle_id]),
            "socket": reverse_socket(found.vehicle_id),
            "suggestions": reverse("api-deficiency-suggestions"),
            "deficiency_detail": reverse("deficiencies-detail", args=["DEFICIENCY"]),
        },
        # The item search on this page (LOC-6): choosing a result moves to its checklist row.
        "find_url": reverse("inspection-vehicle-find-item", args=[found.vehicle_id]),
    }
    try:
        options = report_options(user.organization_id, now)
    except (DatabaseError, ValueError):
        options = {"categories": [], "severities": [], "unavailable": True}
    # The seals of this vehicle, handled where they are inspected (issue #882). The seal page
    # stays for seals whose contents this checklist does not list.
    config["seals"] = {
        "subjects_url": reverse("api-seal-subjects", args=[found.vehicle_id]),
        "scope_url": reverse("api-seal-scope", args=[found.vehicle_id, "KIND", "SUBJECT"]),
        "command_url": reverse("api-seal-command", args=["ACTION"]),
        "report_options": options,
        "can_request_audit": bool(navigation.roles_for(user) & {"SUPERVISOR", "ADMINISTRATOR"}),
    }
    context = {
        "title": found.vehicle.display_name,
        "vehicle": found.vehicle,
        "odometer_unit_label": {"mi": "miles", "km": "kilometres"}.get(odometer_unit),
        "template_label": template.label if template else "",
        "state": shown,
        "state_label": STATE_LABELS[shown],
        "resume_deadline": state.resume_deadline_at,
        "past_deadline": past_deadline,
        "status": _status(user, found.vehicle, now),
        "config": config,
        "report_options": options,
    }
    return render(request, "inspections/session.html", context)


def reverse_socket(vehicle_id):
    """The path of the vehicle live-update socket (cya.live_updates.routing)."""
    return f"/ws/v1/vehicles/{vehicle_id}/live/"
