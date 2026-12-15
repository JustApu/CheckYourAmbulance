"""Administration page for kit and cabinet audit programs and exemptions (SPEC 18.0.0 KAUD-1,
KAUD-4; issue #608).

A Supervisor or Administrator lists the programs, sets one up or changes it (a new revision),
ends one, exempts a sealable kit or cabinet for 1 to 365 days with a reason, and sees the recent
selections. Each change is an audited command in cya.seals.audit_programs, which decides who may
act; hiding the page is a convenience only.
"""

import logging

from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.checklists.models import Compartment, KitInstance, Vehicle
from cya.core.audit_commands import CommandDenied, OperationConflict
from cya.kits import admin_pages
from cya.kits.models import KitDefinition
from cya.kits.sealable import kit_sealable
from cya.kits.views import UNAVAILABLE, _context_ids
from cya.seals import audit_programs as programs
from cya.seals.models import (
    MAX_AUDIT_CANDIDATES,
    MAX_AUDIT_MIN_DAYS,
    MAX_AUDIT_PERIOD_DAYS,
    MAX_EXEMPTION_DAYS,
    MAX_EXEMPTION_REASON,
    KitAuditSelection,
)

logger = logging.getLogger(__name__)

DENIAL = "MANAGE_KIT_AUDIT_PROGRAMS"
OPTION_LIMIT = 500
REVISION_LIMIT = OPTION_LIMIT * 20  # compartment revisions read for the cabinet list
RECENT_SELECTIONS = 20
SAVED = {
    "SET": "Audit program saved.",
    "END": "Audit program ended.",
    "EXEMPT": "Exemption recorded.",
}
MESSAGES = {
    "NO_CHANGE": "Nothing to change: the program already has these settings.",
    "KIT_AUDIT_PROGRAM_ENDED": "That program has ended. Set up a new one instead.",
    "KIT_AUDIT_PROGRAM_NOT_FOUND": "That program no longer exists. Reload the page.",
}


def _number(post, name):
    raw = post.get(name, "").strip()
    if raw == "":
        return None
    if not raw.isdigit() or len(raw) > 6:
        raise programs.AuditProgramError(f"{name.replace('_', ' ')} must be a whole number")
    return int(raw)


def _program_fields(post):
    subject = post.get("subject", "")
    amount_kind = post.get("amount_kind", "")
    amount = _number(post, "amount")
    mode = post.get("mode", "")
    return {
        "subject": subject,
        "kit_definition_id": post.get("kit_definition_id") or None
        if subject == "KIT_DEFINITION"
        else None,
        "mode": mode,
        "period_days": _number(post, "period_days"),
        "select_count": amount if mode == "RANDOM" and amount_kind == "COUNT" else None,
        "select_percent": amount if mode == "RANDOM" and amount_kind == "PERCENT" else None,
        "min_days": _number(post, "min_days"),
    }


def _exemption_subject(value):
    parts = value.split(":")
    if len(parts) == 2 and parts[0] == "kit":
        return {"kit_id": parts[1]}
    if len(parts) == 3 and parts[0] == "slot":
        return {"vehicle_id": parts[1], "slot_id": parts[2]}
    raise programs.AuditProgramError("choose a kit or cabinet to exempt")


def _subject_options(org, now):
    """(sealable kits, sealable cabinets, whether either list was cut short) for the exemption
    form, each list bounded."""
    vehicles = dict(
        Vehicle.objects.filter(organization_id=org, active=True).values_list("id", "display_name")
    )
    kits = list(
        KitInstance.objects.filter(organization_id=org, active=True)
        .order_by("label", "id")
        .values("id", "label", "vehicle_id")[: OPTION_LIMIT + 1]
    )
    truncated = len(kits) > OPTION_LIMIT
    kits = kits[:OPTION_LIMIT]
    sealable = kit_sealable(org, [k["id"] for k in kits], now) if kits else {}
    kit_options = [
        {
            "value": f"kit:{k['id']}",
            "label": k["label"]
            + (f" (on {vehicles[k['vehicle_id']]})" if k["vehicle_id"] in vehicles else ""),
        }
        for k in kits
        if str(k["id"]) in sealable
    ]
    revisions = list(
        Compartment.objects.filter(
            organization_id=org, vehicle_id__in=list(vehicles), effective_at__lte=now
        ).order_by("vehicle_id", "stable_slot_id", "-effective_at", "-revision")[
            : REVISION_LIMIT + 1
        ]
    )
    truncated = truncated or len(revisions) > REVISION_LIMIT
    latest = {}
    for row in revisions[:REVISION_LIMIT]:
        latest.setdefault((row.vehicle_id, row.stable_slot_id), row)
    cabinet_options = sorted(
        (
            {
                "value": f"slot:{vehicle_id}:{slot_id}",
                "label": f"{vehicles[vehicle_id]}: {row.label}",
            }
            for (vehicle_id, slot_id), row in latest.items()
            if row.sealable and not row.retired
        ),
        key=lambda option: option["label"],
    )
    truncated = truncated or len(cabinet_options) > OPTION_LIMIT
    cabinet_options = cabinet_options[:OPTION_LIMIT]
    return kit_options, cabinet_options, truncated


def _subject_names(org, exemptions):
    kits = dict(
        KitInstance.objects.filter(
            organization_id=org, pk__in=[e.kit_id for e in exemptions if e.kit_id]
        ).values_list("id", "label")
    )
    vehicles = dict(
        Vehicle.objects.filter(
            organization_id=org, pk__in=[e.vehicle_id for e in exemptions if e.vehicle_id]
        ).values_list("id", "display_name")
    )
    slots = {}
    for row in Compartment.objects.filter(
        organization_id=org,
        stable_slot_id__in=[e.compartment_slot_id for e in exemptions if e.compartment_slot_id],
    ).order_by("vehicle_id", "stable_slot_id", "-revision"):
        slots.setdefault((row.vehicle_id, row.stable_slot_id), row.label)
    for exemption in exemptions:
        if exemption.kit_id:
            exemption.subject_name = f"Kit {kits.get(exemption.kit_id, '')}"
        else:
            vehicle = vehicles.get(exemption.vehicle_id, "")
            label = slots.get((exemption.vehicle_id, exemption.compartment_slot_id), "")
            exemption.subject_name = f"Cabinet {vehicle}: {label}"
    return exemptions


@never_cache
@require_http_methods(["GET", "POST"])
def audit_programs(request):
    allowed, refused = admin_pages.allowed(request, programs.PROGRAM_ACTION, DENIAL)
    if refused:
        return refused
    user, _roles = allowed
    org = str(user.organization_id)
    here = reverse("seal-audit-programs")

    def page(status=200, errors=None, saved=None):
        now = timezone.now()
        active = list(programs.latest_programs(org, at=now).values())
        ended, ended_truncated = programs.ended_programs(org, at=now)
        anchors = programs.first_revisions(org, [str(p.program_id) for p in active])
        for program in active:
            program.started_at = anchors[str(program.program_id)].recorded_at
        exemptions, exemptions_truncated = programs.shown_exemptions(org, now)
        kit_options, cabinet_options, options_truncated = _subject_options(org, now)
        recent = list(
            KitAuditSelection.objects.filter(organization_id=org)
            .select_related("program_revision__kit_definition")
            .order_by("-recorded_at", "id")[:RECENT_SELECTIONS]
        )
        for selection in recent:
            selection.candidate_count = len(selection.candidates)
            selection.selected_count = len(selection.selected)
        context = {
            "title": "Kit and cabinet audits",
            "active_programs": active,
            "ended_programs": ended,
            "ended_truncated": ended_truncated,
            "exemptions_truncated": exemptions_truncated,
            "options_truncated": options_truncated,
            "option_limit": OPTION_LIMIT,
            "definitions": list(
                KitDefinition.objects.filter(organization_id=org, active=True)
                .order_by("label", "id")
                .values("id", "label")[:OPTION_LIMIT]
            ),
            "exemptions": _subject_names(org, exemptions),
            "kit_options": kit_options,
            "cabinet_options": cabinet_options,
            "recent": recent,
            "max_period": MAX_AUDIT_PERIOD_DAYS,
            "max_min_days": MAX_AUDIT_MIN_DAYS,
            "max_count": MAX_AUDIT_CANDIDATES,
            "max_exemption_days": MAX_EXEMPTION_DAYS,
            "max_reason": MAX_EXEMPTION_REASON,
            "operation_id": admin_pages.new_operation_id(),
            "errors": errors or [],
            "saved": saved,
        }
        return render(request, "seals/audit_programs.html", context, status=status)

    if request.method == "GET":
        return page(saved=SAVED.get(request.GET.get("saved", "")))
    operation_id = admin_pages.operation_id_from(request)
    action = request.POST.get("action", "")
    if operation_id is None or action not in SAVED:
        return page(400, ["The form could not be read; reload the page and try again."])
    context = {**_context_ids(user), "operation_id": operation_id}
    try:
        if action == "SET":
            result = programs.set_audit_program(
                program_id=request.POST.get("program_id") or None,
                **_program_fields(request.POST),
                **context,
            )
        elif action == "END":
            result = programs.end_audit_program(
                program_id=request.POST.get("program_id", ""), **context
            )
        else:
            result = programs.exempt_from_audits(
                reason=request.POST.get("reason", ""),
                days=_number(request.POST, "days"),
                **_exemption_subject(request.POST.get("subject", "")),
                **context,
            )
    except programs.AuditProgramError as error:
        return page(400, [MESSAGES.get(error.code, str(error).capitalize() + ".")])
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except OperationConflict:
        return page(409, ["This form was already used; try again."])
    except ValueError:
        return page(400, ["The form could not be read; reload the page and try again."])
    except UNAVAILABLE as error:
        logger.error("kit audit programs unavailable (%s)", type(error).__name__)
        return page(503, ["The change could not be completed; nothing was changed. Try again."])
    if result.operation_reused:
        return page(409, [admin_pages.REUSED])
    saved = {"SET": "SET", "END": "END"}.get(action, "EXEMPT")
    return HttpResponseRedirect(f"{here}?saved={saved}")


def _candidate_names(org, candidates):
    """{(subject, vehicle id, id): name} for a selection's recorded candidates (bounded by
    MAX_AUDIT_CANDIDATES)."""
    kit_ids = [c["id"] for c in candidates if c["subject"] == "kit"]
    vehicle_ids = {c["vehicle_id"] for c in candidates}
    kits = dict(
        KitInstance.objects.filter(organization_id=org, pk__in=kit_ids).values_list("id", "label")
    )
    vehicles = dict(
        Vehicle.objects.filter(organization_id=org, pk__in=list(vehicle_ids)).values_list(
            "id", "display_name"
        )
    )
    slots = {}
    slot_ids = [c["id"] for c in candidates if c["subject"] == "slot"]
    if slot_ids:
        for row in Compartment.objects.filter(
            organization_id=org, vehicle_id__in=list(vehicle_ids), stable_slot_id__in=slot_ids
        ).order_by("vehicle_id", "stable_slot_id", "-revision"):
            slots.setdefault((str(row.vehicle_id), str(row.stable_slot_id)), row.label)
    names = {}
    for c in candidates:
        vehicle = vehicles.get(c["vehicle_id"], "")
        if c["subject"] == "kit":
            names[("kit", c["vehicle_id"], c["id"])] = f"Kit {kits.get(c['id'], '')} on {vehicle}"
        else:
            label = slots.get((c["vehicle_id"], c["id"]), "")
            names[("slot", c["vehicle_id"], c["id"])] = f"Cabinet {vehicle}: {label}"
    return names


@never_cache
@require_http_methods(["GET"])
def selection_detail(request, selection_id):
    """How one selection was made (KAUD-3): the program revision, the period, every candidate
    with its weight, the seed and the result, all as recorded."""
    allowed, refused = admin_pages.allowed(request, programs.PROGRAM_ACTION, DENIAL)
    if refused:
        return refused
    user, _roles = allowed
    org = str(user.organization_id)
    selection = (
        KitAuditSelection.objects.filter(organization_id=org, pk=selection_id)
        .select_related("program_revision__kit_definition")
        .first()
    )
    if selection is None:
        raise Http404("no such selection")
    chosen = {(c["subject"], c["vehicle_id"], c["id"]) for c in selection.selected}
    names = _candidate_names(org, selection.candidates)
    rows = [
        {
            "name": names[(c["subject"], c["vehicle_id"], c["id"])],
            "weight_days": c["weight_days"],
            "selected": (c["subject"], c["vehicle_id"], c["id"]) in chosen,
        }
        for c in selection.candidates
    ]
    context = {
        "title": "How an audit selection was made",
        "selection": selection,
        "program": selection.program_revision,
        "rows": rows,
    }
    return render(request, "seals/audit_selection.html", context)
