"""Kit instance screens (SPEC 4.6 KDEF-3, 4.8 CFG-5; issue #130 part 5c).

Supervisors, Supply Officers and Administrators (manage_kit_assignment, PERM-32) see a
vehicle's physical kits, assign one from stock, move one to another compartment of the same
vehicle, and return one to stock. Creating a kit and moving it between vehicles are fleet-wide
work, on the physical kits pages.

Supervisors and Administrators also set here whether one physical kit is sealable (SEAL-1;
issue #882). The setting belongs to that kit, not to its kit type.
"""

import logging
from urllib.parse import urlencode

from django.db.models import OuterRef, Subquery
from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from cya.authorization.backend import canonical_id
from cya.authorization.policy import permitted
from cya.checklists.models import Compartment, KitInstance
from cya.core.audit_commands import CommandDenied, OperationConflict
from cya.core.models import CommandReceipt
from cya.kits import admin_pages, seal_settings
from cya.kits import positions as position_rules
from cya.kits.commands import KitChanged, KitError, record_kit_assignment
from cya.kits.models import KitAssignmentEvent, KitInstanceDefinition
from cya.kits.sealable import SealableError, designate_kit_sealable, kit_sealable
from cya.kits.views import UNAVAILABLE, _context_ids
from cya.shell import navigation

logger = logging.getLogger(__name__)

ACTION = "manage_kit_assignment"
DENIAL = "MANAGE_KIT_ASSIGNMENT"
SAVED = {
    "assign": "Physical kit assigned.",
    "place": "Physical kit moved to the chosen compartment.",
    "stock": "Physical kit returned to unassigned stock.",
    "sealable-on": "Physical kit set as sealable. It counts as open until someone inspects it in full and seals it.",
    "sealable-off": "Physical kit set as not sealable. Its contents are now checked one by one.",
}


@never_cache
@require_GET
def vehicles(request):
    allowed, refused = admin_pages.allowed(request, ACTION, DENIAL)
    if refused:
        return refused
    # Issue #894: the fleet-wide kit list finds a kit, places it and leads to each vehicle's kits.
    return HttpResponseRedirect(reverse("kit-instance-locations"))


def _kits(user, org, vehicle, compartments):
    """compartments are the vehicle's latest revisions; a kit keeps the row it was placed on."""
    names = {str(row.stable_slot_id): row.label for row in compartments}
    latest = (
        KitAssignmentEvent.objects.filter(kit=OuterRef("pk")).order_by("-sequence").values("pk")[:1]
    )
    kits = list(
        KitInstance.objects.filter(organization_id=org, vehicle=vehicle, active=True)
        .annotate(latest_event=Subquery(latest))
        .select_related("compartment")
        .order_by("label", "id")
    )
    definitions = dict(
        KitInstanceDefinition.objects.filter(kit__in=kits).values_list(
            "kit_id", "definition__label"
        )
    )
    sealable = kit_sealable(org, [kit.pk for kit in kits], timezone.now())
    states = seal_settings.seal_states(user, vehicle)
    return [
        {
            "id": str(kit.pk),
            "sealable": str(kit.pk) in sealable,
            "seal": seal_settings.UNAVAILABLE_CHIP
            if states is None
            else states.get(("kit", str(kit.pk))),
            "seal_operation_id": admin_pages.new_operation_id(),
            "operation_id": admin_pages.new_operation_id(),
            "place_operation_id": admin_pages.new_operation_id(),
            "label": kit.label,
            "expected_event": str(kit.latest_event or ""),
            "slot": str(kit.compartment.stable_slot_id) if kit.compartment else "",
            "compartment": names.get(str(kit.compartment.stable_slot_id), kit.compartment.label)
            if kit.compartment
            else "",
            "definition": definitions.get(kit.pk, ""),
        }
        for kit in kits
    ]


def _page(request, user, vehicle, *, status=200, errors=None, form=None):
    org = str(user.organization_id)
    prefill = form or {
        "kit_id": request.POST.get("kit_id", ""),
        "compartment_id": request.POST.get("compartment_id", ""),
    }
    stock = list(
        KitInstance.objects.filter(organization_id=org, active=True, vehicle__isnull=True).order_by(
            "label", "id"
        )
    )
    stock_definitions = dict(
        KitInstanceDefinition.objects.filter(kit__in=stock).values_list(
            "kit_id", "definition__label"
        )
    )
    roles = navigation.roles_for(user)
    found = [row for row, _key in position_rules.positions(org, str(vehicle.pk), "COMPARTMENT")]
    context = {
        "title": f"Physical kits: {vehicle.display_name}",
        "can_manage_definitions": permitted("manage_kit_definitions", str(user.pk), roles),
        "can_manage_positions": permitted("manage_vehicle_positions", str(user.pk), roles),
        "vehicle": vehicle,
        "workspace": admin_pages.workspace(user, vehicle, "kits"),
        "can_designate": seal_settings.may_designate(user),
        "kits": _kits(user, org, vehicle, found),
        "stock_kits": [
            {
                "id": str(k.pk),
                "label": k.label,
                "definition": stock_definitions.get(k.pk, "(no kit type)"),
            }
            for k in stock
        ],
        "compartments": [row for row in found if not row.retired],
        "form": prefill,
        "add_operation_id": admin_pages.new_operation_id(),
        "errors": errors or [],
        "saved": SAVED.get(request.GET.get("saved", "")),
    }
    return render(request, "kits/kit_instances.html", context, status=status)


def _assign(request, user, vehicle):
    operation_id = admin_pages.operation_id_from(request)
    form = {
        "kit_id": request.POST.get("kit_id", ""),
        "compartment_id": request.POST.get("compartment_id", ""),
    }
    if operation_id is None:
        return _page(
            request,
            user,
            vehicle,
            status=400,
            errors=["the form was not valid; try again"],
            form=form,
        )
    if not form["kit_id"] or not form["compartment_id"]:
        return _page(
            request,
            user,
            vehicle,
            status=400,
            errors=["choose a physical kit and compartment"],
            form=form,
        )
    try:
        result = record_kit_assignment(
            kit_id=form["kit_id"],
            active=True,
            vehicle_id=str(vehicle.pk),
            compartment_id=form["compartment_id"],
            **{**_context_ids(user), "operation_id": operation_id},
        )
    except OperationConflict:
        return _page(request, user, vehicle, status=409, errors=[admin_pages.REUSED], form=form)
    except (KitError, ValueError) as error:
        return _page(request, user, vehicle, status=400, errors=[str(error)], form=form)
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except UNAVAILABLE as error:
        logger.error("kit assignment unavailable (%s)", type(error).__name__)
        return _page(
            request,
            user,
            vehicle,
            status=503,
            errors=["the change could not be completed; nothing was changed. Try again."],
            form=form,
        )
    if result.operation_reused:
        return _page(request, user, vehicle, status=409, errors=[admin_pages.REUSED], form=form)
    url = reverse("vehicle-kit-instances", args=[vehicle.pk])
    return HttpResponseRedirect(url + "?" + urlencode({"saved": "assign"}))


def _is_there(user, vehicle, kit_id, compartment_id):
    """Whether the kit is in that compartment slot already, whichever revision placed it."""
    try:
        kit_id, compartment_id = canonical_id(kit_id), canonical_id(compartment_id)
    except ValueError:
        return False  # the command refuses it
    slot = KitInstance.objects.filter(
        organization_id=user.organization_id, pk=kit_id, vehicle=vehicle, active=True
    ).values_list("compartment__stable_slot_id", flat=True)
    return Compartment.objects.filter(
        pk=compartment_id, vehicle=vehicle, stable_slot_id__in=slot
    ).exists()


def _place(request, user, vehicle):
    """Move a kit already on this vehicle to another of its compartments."""
    kit_id = request.POST.get("kit_id", "")
    target = request.POST.get("compartment_id", "")
    operation_id = admin_pages.operation_id_from(request)
    if operation_id is None:
        return _page(
            request, user, vehicle, status=400, errors=["the form was not valid; try again"]
        )
    if not target:
        return _page(request, user, vehicle, status=400, errors=["choose a compartment"])
    # A resubmitted form finds the kit where it put it; the command answers that as a replay.
    recorded = CommandReceipt.objects.filter(
        organization_id=user.organization_id, operation_id=operation_id
    ).exists()
    if not recorded and _is_there(user, vehicle, kit_id, target):
        return _page(
            request, user, vehicle, status=400, errors=["this kit is already in that compartment"]
        )
    try:
        result = record_kit_assignment(
            kit_id=kit_id,
            active=True,
            vehicle_id=str(vehicle.pk),
            compartment_id=target,
            expected_vehicle_id=str(vehicle.pk),
            expected_event_id=request.POST.get("expected_event", ""),
            **{**_context_ids(user), "operation_id": operation_id},
        )
    except OperationConflict:
        return _page(request, user, vehicle, status=409, errors=[admin_pages.REUSED])
    except KitChanged:
        return _page(
            request,
            user,
            vehicle,
            status=409,
            errors=["this kit was moved since the page loaded; its current place is shown now"],
        )
    except (KitError, ValueError) as error:
        return _page(request, user, vehicle, status=400, errors=[str(error)])
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except UNAVAILABLE as error:
        logger.error("kit placement unavailable (%s)", type(error).__name__)
        return _page(
            request,
            user,
            vehicle,
            status=503,
            errors=["the change could not be completed; nothing was changed. Try again."],
        )
    if result.operation_reused:
        return _page(request, user, vehicle, status=409, errors=[admin_pages.REUSED])
    url = reverse("vehicle-kit-instances", args=[vehicle.pk])
    return HttpResponseRedirect(url + "?" + urlencode({"saved": "place"}))


def _return_to_stock(request, user, vehicle):
    operation_id = admin_pages.operation_id_from(request)
    kit_id = request.POST.get("kit_id", "")
    if operation_id is None:
        return _page(
            request, user, vehicle, status=400, errors=["the form was not valid; try again"]
        )
    try:
        result = record_kit_assignment(
            kit_id=kit_id,
            active=True,
            expected_vehicle_id=str(vehicle.pk),
            **{**_context_ids(user), "operation_id": operation_id},
        )
    except OperationConflict:
        return _page(request, user, vehicle, status=409, errors=[admin_pages.REUSED])
    except (KitError, ValueError) as error:
        return _page(request, user, vehicle, status=400, errors=[str(error)])
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except UNAVAILABLE as error:
        logger.error("kit return to stock unavailable (%s)", type(error).__name__)
        return _page(
            request,
            user,
            vehicle,
            status=503,
            errors=["the change could not be completed; nothing was changed. Try again."],
        )
    if result.operation_reused:
        return _page(request, user, vehicle, status=409, errors=[admin_pages.REUSED])
    url = reverse("vehicle-kit-instances", args=[vehicle.pk])
    return HttpResponseRedirect(url + "?" + urlencode({"saved": "stock"}))


def _set_sealable(request, user, vehicle):
    operation_id = admin_pages.operation_id_from(request)
    sealable = seal_settings.wanted(request.POST.get("sealable"))
    kit_id = request.POST.get("kit_id", "")
    if operation_id is None or sealable is None:
        return _page(
            request, user, vehicle, status=400, errors=["the form was not valid; try again"]
        )
    try:
        result = designate_kit_sealable(
            kit_id=kit_id,
            sealable=sealable,
            **{**_context_ids(user), "operation_id": operation_id},
        )
    except OperationConflict:
        return _page(request, user, vehicle, status=409, errors=[admin_pages.REUSED])
    except (SealableError, ValueError) as error:
        return _page(request, user, vehicle, status=400, errors=[str(error)])
    except CommandDenied:
        return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except UNAVAILABLE as error:
        logger.error("kit sealable setting unavailable (%s)", type(error).__name__)
        return _page(
            request,
            user,
            vehicle,
            status=503,
            errors=["the change could not be completed; nothing was changed. Try again."],
        )
    if result.operation_reused:
        return _page(request, user, vehicle, status=409, errors=[admin_pages.REUSED])
    url = reverse("vehicle-kit-instances", args=[vehicle.pk])
    saved = "sealable-on" if sealable else "sealable-off"
    return HttpResponseRedirect(url + "?" + urlencode({"saved": saved}))


@never_cache
@require_http_methods(["GET", "POST"])
def vehicle_kit_instances(request, vehicle_id):
    allowed, refused = admin_pages.allowed(request, ACTION, DENIAL)
    if refused:
        return refused
    user, _roles = allowed
    vehicle = admin_pages.vehicle_of(user, vehicle_id)
    if request.method == "GET":
        return _page(request, user, vehicle)
    if request.POST.get("stage") == "assign":
        return _assign(request, user, vehicle)
    if request.POST.get("stage") == "place":
        return _place(request, user, vehicle)
    if request.POST.get("stage") == "stock":
        return _return_to_stock(request, user, vehicle)
    if request.POST.get("stage") == "sealable":
        return _set_sealable(request, user, vehicle)
    return _page(request, user, vehicle, status=400, errors=["the request was not valid"])
