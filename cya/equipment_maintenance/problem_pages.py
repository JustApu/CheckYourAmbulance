"""Pages to report and follow up a problem about an asset (SPEC §11.12 EQC-11, issue #836).

Every route here is about an asset: the problem itself says which one, never a form. The shared
problem code is reached through the Vehicle checks facade. *Check equipment* alone is enough for
these pages; each step is decided again by its command (MAZ-4, MAZ-6).
"""

import logging
import uuid
from datetime import UTC, datetime
from functools import wraps

from django.http import Http404, HttpResponseRedirect, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, OperationConflict
from cya.core.local_time import resolve_local
from cya.equipment_maintenance import problem_subject
from cya.maintenance import assets
from cya.maintenance.check_gate import equipment_checks_page
from cya.maintenance.check_policy import check_access
from cya.maintenance.problems import asset_work_of_problem
from cya.maintenance.rule_pages import module_nav
from cya.maintenance.work_forms import local_input
from cya.routing.modules import EQUIPMENT_MAINTENANCE
from cya.shell import navigation
from cya.shell.views import deny_section
from cya.vehicle_checks import facade as checks

logger = logging.getLogger(__name__)
CHANGED = "Someone else changed this problem. Reload the page, then decide again."
INVALID = "The change could not be confirmed. Reload the page before trying again."
REUSED = "Reload the page and try again."
REFUSALS = {
    "ACKNOWLEDGEMENT_MAXIMUM_UNCONFIGURED": (
        "An administrator must set the longest acknowledgement period first."
    ),
    "ACKNOWLEDGEMENT_PERIOD_TOO_LONG": "Choose a shorter period.",
    "ACKNOWLEDGEMENT_PERIOD_OUT_OF_RANGE": "Choose a period within the range shown.",
    "ALREADY_LINKED": "These problems are already linked.",
    "ALREADY_IN_SCOPE": "That item already needs a verification check.",
    "ALREADY_SUSPENDED": "The checks of that item are already suspended.",
    "ASSET_RETIRED": "A problem cannot be reported for a retired or written-off asset.",
    "ASSIGNEE_UNCHANGED": "That person already has this problem.",
    "DEADLINE_UNCHANGED": "That is already the deadline.",
    "DEFICIENCY_CHANGED": CHANGED,
    "DEFICIENCY_NOT_ACTIVE": "This problem is closed.",
    "DEPENDENCY_UNCHANGED": "Nothing was different.",
    "EMPTY_SCOPE": (
        "None of the affected items is on the asset's checklist now, so there is nothing to verify."
    ),
    "INVALID_ASSIGNEE": "That person cannot be assigned. Choose someone from the list.",
    "INVALID_DEADLINE": "Choose a deadline in the future.",
    "INVALID_EXTENSION_DATE": "Choose a date after the current deadline and in the future.",
    "INVALID_FOLLOW_UP": "Choose a follow-up time in the future, or leave it empty.",
    "INVALID_TRANSITION": "This problem's status does not allow that now.",
    "ITEM_NOT_IN_CHECKLIST": "An item is no longer on the asset's checklist. Choose again.",
    "ITEM_NOT_IN_SCOPE": "An item is not part of this problem. Choose again.",
    "NO_DEADLINE": "This problem has no deadline to extend.",
    "NOT_LINKED": "That link was already removed.",
    "NOT_FOUND": "That was not found. Reload the page and choose again.",
    "REQUEST_ALREADY_DECIDED": "That request was already decided.",
    "REQUEST_SUPERSEDED": "A newer deadline replaced that request.",
    "SCOPE_AVAILABLE": "There are items to verify, so record the repair instead.",
    "SEVERITY_UNCHANGED": "That is already the severity.",
    "SUSPENSION_ALREADY_ENDED": "That suspension already ended.",
    "UNKNOWN_CATEGORY": "That category is no longer available. Choose again.",
    "UNKNOWN_SEVERITY": "That severity is no longer available. Choose again.",
}
FIELD_NAMES = {
    "acknowledgement_until": "period",
    "action_plan": "action plan",
    "assignee_id": "person",
    "category_id": "category",
    "deadline": "date and time",
    "follow_up_at": "follow-up date and time",
    "item_ids": "items",
    "period_days": "period in days",
    "proposed_deadline": "date and time",
}
TIMES = frozenset({"deadline", "proposed_deadline", "follow_up_at"})
# Left empty, these are not sent; every other empty field is refused by its command.
OPTIONAL = {
    "dependency": {"follow_up_at"},
    "dependency-revise": {"follow_up_at"},
    "dependency-exit": {"return_to"},
    "extension-decision": {"deadline"},
    "suspend": {"explanation"},
    "end-suspension": {"explanation"},
}
# The steps in each part of the page that opens by itself when one of them was refused.
UPDATE_STEPS = frozenset(
    {"note", "dependency", "dependency-revise", "dependency-exit", "extension"}
)
MANAGE_STEPS = frozenset(
    {
        "assign",
        "deadline",
        "extension-decision",
        "acknowledge",
        "regrade",
        "expand",
        "suspend",
        "admin-close",
        "admin-reopen",
    }
)
REPORT_FIELDS = ("category_id", "severity", "summary", "description")


class _Incomplete(ValueError):
    """What the person has to complete, in words for the page."""


def _enter(request, action="see_equipment_checks"):
    """(user, access, None), or (None, None, the response) for someone who may not."""
    user = request.cya_user
    if user is None:
        return None, None, sign_in_redirect(request)
    access = check_access(user)
    if not access.may(action):
        roles = navigation.roles_for(user)
        denial = f"{action}_{EQUIPMENT_MAINTENANCE}".upper()
        return None, None, deny_section(request, user, roles, denial)
    return user, access, None


def _identity(value):
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise Http404 from None


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


# The parts of each page that it shares with a vehicle's problems.
PARTS = {
    "problem": ("styles", "photos", "photos_script"),
    "problem_list": ("styles", "filters", "pagination"),
    "problem_report": ("styles",),
}


def _page(request, template, access, context, *, status=200, top=False):
    return render(
        request,
        f"equipment_maintenance/{template}.html",
        {
            "cya_module_nav": module_nav(EQUIPMENT_MAINTENANCE, access.groups, "problems", top=top),
            "may_report": access.may("create_deficiency"),
            **context,
            "parts": checks.asset_problem_parts(request, context, *PARTS[template]),
        },
        status=status,
    )


def _shown_or_unavailable(view):
    """A page whose records cannot be read says so, as a vehicle's problem page does."""

    @wraps(view)
    def shown(request, *args, **kwargs):
        try:
            return view(request, *args, **kwargs)
        except (*admin_pages.UNAVAILABLE, checks.asset_problem_error(), ValueError) as error:
            logger.error("problem page unavailable: %s (%s)", view.__name__, type(error).__name__)
            context = {"title": "Problems temporarily unavailable"}
            return render(
                request, "equipment_maintenance/problems_unavailable.html", context, status=503
            )

    return shown


def _guarded(methods):
    def decorate(view):
        return never_cache(
            equipment_checks_page(require_http_methods(methods)(_shown_or_unavailable(view)))
        )

    return decorate


def _local_time(request, value):
    """The instant of a date and time on the agency's clock; its offset if it has one."""
    try:
        found = datetime.fromisoformat(value)
        if found.tzinfo is not None:
            return found.astimezone(UTC)
        return resolve_local(found.date(), found.time(), request.cya_user.organization.station_zone)
    except (ValueError, OverflowError):
        raise _Incomplete("Enter a valid date and time.") from None


def _run(call, context):
    """(what the command answered, None), or (None, (HTTP status, message))."""
    try:
        result = call(context)
    except CommandDenied:
        return None, (403, "Not permitted.")
    except OperationConflict:
        return None, (409, REUSED)
    except checks.asset_problem_error() as error:
        if error.code == "MALFORMED_REQUEST":
            name = (error.path or "").split(".")[-1]
            if name == "expected_event_id":
                return None, (409, CHANGED)
            what = FIELD_NAMES.get(name, name.replace("_", " "))
            return None, (400, f"Check the {what}." if what else INVALID)
        message = REFUSALS.get(error.code, INVALID)
        return None, (409 if error.status == 422 else error.status, message)
    except admin_pages.UNAVAILABLE as error:
        logger.error("problem change unavailable (%s)", type(error).__name__)
        return None, (503, INVALID)
    if result.operation_reused:
        return None, (409, REUSED)
    return result.body, None


def _context(request):
    """The ids of a command, with the operation id of the form; None without a valid one."""
    operation_id = admin_pages.operation_id_from(request)
    if operation_id is None:
        return None
    return {**admin_pages.context_ids(request.cya_user), "operation_id": operation_id}


# The list -------------------------------------------------------------------------------------


@_guarded(["GET", "HEAD"])
def problem_list(request):
    user, access, refused = _enter(request)
    if refused:
        return refused
    organization_id = str(user.organization_id)
    names = {row.pk: row.display_name for row in assets.asset_subjects(organization_id)}

    def named(text):
        wanted = text.casefold()
        return [pk for pk, name in names.items() if wanted in name.casefold()]

    context = checks.asset_problem_list(request, organization_id, named)
    for row in context["page"]["rows"]:
        row.asset_name = names.get(str(row.deficiency.asset_id), "Asset not shown")
    title = "Equipment problems"
    if context["filter_submitted"]:
        title = f"{title} ({context['page']['total']} matching)"
    return _page(
        request,
        "problem_list",
        access,
        {**context, "title": title, "filter_action": reverse("equipment-maintenance-problems")},
        top=True,
    )


# Reporting --------------------------------------------------------------------------------------


def _report_values(request):
    posted = request.POST
    about = posted.get("about", "")
    if about not in ("asset", "item"):
        raise _Incomplete("Choose what the problem is about.")
    values = {name: posted.get(name, "").strip() for name in REPORT_FIELDS}
    for name in REPORT_FIELDS:
        if not values[name]:
            raise _Incomplete(f"Enter the {FIELD_NAMES.get(name, name)}.")
    if about == "item":
        if not posted.get("item_id"):
            raise _Incomplete("Choose the item.")
        values["item_id"] = posted["item_id"]
    else:
        values["item_ids"] = posted.getlist("item_ids")
    return values


@_guarded(["GET", "HEAD", "POST"])
def problem_new(request):
    """Report a problem: choose the asset, then say what is wrong with it."""
    user, access, refused = _enter(request, "create_deficiency")
    if refused:
        return refused
    organization_id, now = str(user.organization_id), timezone.now()
    chosen = request.POST.get("asset") or request.GET.get("asset")
    error, status = None, 200
    asset = None
    if chosen:
        found = assets.asset_subjects(organization_id, [_identity(chosen)])
        if not found:
            raise Http404
        asset = found[0]
    if request.method == "POST":
        if asset is None:
            raise Http404
        context = _context(request)
        try:
            values = _report_values(request)
        except _Incomplete as missing:
            status, error = 400, str(missing)
        else:
            if context is None:
                status, error = 400, REUSED
            else:
                body, failure = _run(
                    lambda ids: checks.report_asset_problem(asset_id=asset.pk, **values, **ids),
                    context,
                )
                if failure is None:
                    page = reverse("equipment-maintenance-problem", args=[body["deficiency_id"]])
                    return HttpResponseRedirect(f"{page}?saved=report")
                status, error = failure
                if status == 403:
                    return _forbidden(request)
    items = []
    if asset is not None and asset.active:
        held = problem_subject.items(organization_id, asset.pk, now)
        named = problem_subject.item_names(organization_id, asset.pk)
        items = [(item_id, named[(version, item_id)]) for item_id, version in held.items()]
    return _page(
        request,
        "problem_report",
        access,
        {
            "title": "Report an equipment problem",
            "asset": asset,
            "assets": assets.asset_subjects(organization_id, active_only=True)
            if asset is None
            else [],
            "items": sorted(items, key=lambda item: item[1].casefold()),
            "options": checks.asset_problem_choices(organization_id, now) if asset else {},
            "open_problems": checks.asset_problem_summaries(organization_id, asset_id=asset.pk)
            if asset
            else [],
            "form": request.POST,
            "chosen_items": request.POST.getlist("item_ids"),
            "operation_id": admin_pages.operation_id_from(request)
            if error and error != REUSED
            else admin_pages.new_operation_id(),
            "error": error,
        },
        status=status,
    )


# One problem --------------------------------------------------------------------------------------


def _step_values(request, step):
    values = {}
    for name in checks.asset_problem_step_fields(step):
        if name == "items":
            values["items"] = [{"item_id": item} for item in request.POST.getlist("items")]
            if not values["items"]:
                raise _Incomplete("Choose at least one item.")
            continue
        value = request.POST.get(name, "").strip()
        if not value:
            if name in OPTIONAL.get(step, ()):
                continue
            words = FIELD_NAMES.get(name, name.removesuffix("_id").replace("_", " "))
            raise _Incomplete(f"Enter the {words}.")
        if name in TIMES:
            value = _local_time(request, value)
        elif name == "period_days":
            if not (value.isascii() and value.isdigit() and len(value) < 5):
                raise _Incomplete("Enter the period as a number of days.")
            value = int(value)
        values[name] = value
    return values


def _take_step(request, problem_id, step):
    """None when the step was saved, else (HTTP status, message)."""
    context = _context(request)
    if context is None:
        return 400, REUSED
    try:
        values = _step_values(request, step)
    except _Incomplete as missing:
        return 400, str(missing)
    _body, failure = _run(
        lambda ids: checks.asset_problem_step(
            step,
            deficiency_id=problem_id,
            expected_event_id=request.POST.get("expected_event_id", ""),
            values=values,
            context=ids,
        ),
        context,
    )
    return failure


@_guarded(["GET", "HEAD", "POST"])
def problem(request, problem_id):
    user, access, refused = _enter(request)
    if refused:
        return refused
    problem_id = _identity(problem_id)
    failure, step = None, request.POST.get("step", "")
    if request.method == "POST":
        if checks.asset_problem(user, problem_id) is None:
            raise Http404
        if checks.asset_problem_step_fields(step) is None:
            failure = 400, "Choose a valid step."
        else:
            failure = _take_step(request, problem_id, step)
            if failure is None:
                page = reverse("equipment-maintenance-problem", args=[problem_id])
                return HttpResponseRedirect(f"{page}?saved={step}")
            if failure[0] == 403:
                return _forbidden(request)
    return _problem_page(request, user, access, problem_id, step, failure)


def _problem_page(request, user, access, problem_id, step, failure):
    found = checks.asset_problem(user, problem_id)
    if found is None:
        raise Http404
    organization_id = str(user.organization_id)
    asset_id = found["asset_id"]
    subject = assets.asset_subjects(organization_id, [asset_id])
    named = problem_subject.item_names(organization_id, asset_id)
    header = found["problem"]
    status, error = failure or (200, None)
    # A refused form keeps what was posted, with its ids: a form that is out of date stays refused
    # until the page is reloaded, and one whose outcome is unknown can be sent again safely.
    failed = step if failure else ""

    def form(name, key=None, value=None):
        mine = failed == name and (key is None or request.POST.get(key) == value)
        kept = admin_pages.operation_id_from(request) if mine and error != REUSED else None
        return {
            "step": name,
            "operation_id": kept or admin_pages.new_operation_id(),
            "event_id": request.POST.get("expected_event_id", "")
            if mine
            else found["expected_event_id"],
            "posted": request.POST if mine else {},
            "items": request.POST.getlist("items") if mine else [],
            "failed": mine,
        }

    for row in found["pending_extensions"]:
        row["form"] = form("extension-decision", "request_event_id", row["request_event_id"])
    asset_names = {row.pk: row.display_name for row in assets.asset_subjects(organization_id)}
    for row in found["related"] + found["link_choices"].get("assets", []):
        row["asset"] = asset_names.get(row["asset_id"]) if row["asset_id"] else None
    for row in found["related"]:
        row["form"] = form("unlink", "related_deficiency_id", row["id"])
    for row in found["suspensions"]:
        row["label"] = named.get(row["item_id"], "Item")
        row["form"] = form("end-suspension", "suspension_id", row["suspension_id"])
    for row in found["scope"]:
        row.label = named.get((str(row.asset_item_version_id), str(row.asset_item_id)), "Item")
        row.uncheckable = not row.satisfied and str(row.asset_item_id) not in found["in_force"]
    verify_url = None
    if (
        subject
        and subject[0].active
        and access.may("record_independent_check")
        and any(not row.satisfied and not row.uncheckable for row in found["scope"])
    ):
        page = reverse("equipment-asset-check", args=[asset_id])
        verify_url = f"{page}?verifies={header.pk}"
    about = None
    if header.asset_item_id is not None:
        about = named.get((str(header.asset_item_version_id), str(header.asset_item_id)), "Item")
    saved = "Problem reported" if request.GET.get("saved") == "report" else None
    return _page(
        request,
        "problem",
        access,
        {
            **found,
            "title": header.summary,
            "asset": subject[0] if subject else None,
            "about_item": about,
            "verify_url": verify_url,
            "scope_uncheckable": any(row.uncheckable for row in found["scope"]),
            "follow_up_prefill": local_input(found["follow_up_prefill"]),
            "maintenance_work": asset_work_of_problem(user, problem_id),
            "affected": sorted(
                named.get((version, item), "Item") for item, version in found["affected"]
            ),
            "expandable": [(item, named.get(item, "Item")) for item in found["expandable"]],
            "suspendable": [(item, named.get(item, "Item")) for item in found["suspendable"]],
            "assignees": problem_subject.assignees(organization_id)
            if found["steps"]["assign"]
            else [],
            "steps": {
                name.replace("-", "_"): form(name)
                for name, offered in found["steps"].items()
                if offered
            },
            "may_end_suspension": "suspend" in found["steps"] and found["steps"]["suspend"],
            "updates_open": bool(found["dependency"]) or failed in UPDATE_STEPS,
            "manage_open": failed in MANAGE_STEPS,
            "error": error,
            "saved_notice": None
            if failure
            else saved or checks.asset_problem_saved(request.GET.get("saved", "")),
        },
        status=status,
    )


# Photos: the shared photo API, for this module's people --------------------------------------------


def _photo_view(name, methods):
    @never_cache
    @equipment_checks_page
    @require_http_methods(methods)
    def view(request, problem_id, **values):
        user = request.cya_user
        if user is None:
            return JsonResponse({"code": "AUTHENTICATION_REQUIRED"}, status=401)
        if not check_access(user).may("see_equipment_checks"):
            _user, _access, refused = _enter(request)
            code = "AUTHORIZATION_UNAVAILABLE" if refused.status_code == 503 else "FORBIDDEN"
            return JsonResponse({"code": code}, status=refused.status_code)
        return checks.asset_problem_photos(name, request, deficiency_id=problem_id, **values)

    return view


problem_photos = _photo_view("photos", ["GET", "POST"])
problem_photo_image = _photo_view("image", ["GET"])
problem_photo_removals = _photo_view("removals", ["POST"])
problem_photo_purges = _photo_view("purges", ["POST"])
