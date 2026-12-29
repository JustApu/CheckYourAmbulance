"""What is due, the rules of a vehicle or an asset, and setup (SPEC 19.0.0 MDUE-7).

What is due is daily work, for anyone with a permission of the module. Setup is separate and needs
the manage-rules group. Every view takes the module from its route, so both maintenance modules use them.
"""

import logging
from functools import wraps
from zoneinfo import ZoneInfo

from django.core.paginator import Paginator
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict
from cya.maintenance import contracts as contract_commands
from cya.maintenance import rule_forms as forms
from cya.maintenance import rules
from cya.maintenance.access import user_groups
from cya.maintenance.assets import asset_contexts
from cya.maintenance.check_gate import equipment_checks_open
from cya.maintenance.due_list import STATES, due_items, rule_history, rule_items
from cya.maintenance.grants import ACTION as ACCESS_ACTION
from cya.maintenance.models import MaintenanceTemplate
from cya.maintenance.subjects import VEHICLE_SCOPE, scope_for_module
from cya.maintenance.vehicles import latest_readings
from cya.routing.modules import VEHICLE_MAINTENANCE
from cya.shell import navigation
from cya.shell.views import deny_section

logger = logging.getLogger(__name__)

PAGE_SIZE = 100
CHOOSE_AGAIN = "A chosen {kind} is no longer available. Choose the {kind}s again."
UNAVAILABLE = "The change could not be confirmed. Reload the page before trying again."
MODULE_LABELS = {
    "vehicle_maintenance": "Vehicle maintenance",
    "equipment_maintenance": "Equipment maintenance",
}


# Pages that are not named after the module and the page.
OWN_NAMES = {("equipment_maintenance", "assets"): "equipment-assets"}


def _url(module, page="", *args):
    """A page of the module; the same page of the other module has the same name but for it."""
    name = module.replace("_", "-") + (f"-{page}" if page else "")
    return reverse(OWN_NAMES.get((module, page), name), args=args)


def _open(request, module, group="view"):
    """(user, groups, None), or (None, None, the response) for someone without the group."""
    user = request.cya_user
    if user is None:
        return None, None, sign_in_redirect(request)
    groups = user_groups(user, module)
    if group not in groups:
        action = f"{group}_{module}".upper()
        roles = navigation.roles_for(user)
        return None, None, deny_section(request, user, roles, action)
    return user, groups, None


def module_nav(module, groups, current="", *, top=False):
    """The module's own navigation: daily pages, then setup for those who may."""
    kind = scope_for_module(module).kind
    pages = [
        ("", "What is due"),
        (f"{kind}s", f"{kind}s".capitalize()),
        ("work-list", "Work"),
        ("reports", "Reports"),
        ("vendors", "Vendors"),
    ]
    if rules.GROUP in groups:
        pages.append(("setup", "Templates and warnings"))
    if "contracts" in groups:
        pages.append(("contracts", "Contracts"))
    if kind == "asset" and equipment_checks_open():
        problems = [("problems", "Problems"), ("check-reports", "Check reports")]
        # Someone with a group of equipment checks and no view has no other page of the module
        # (MAZ-6).
        pages = [*pages[:2], *problems, *pages[2:]] if "view" in groups else problems
        if "manage_checks" in groups:
            pages.append(("checklist-templates", "Checklist templates"))
    return {
        "label": MODULE_LABELS[module],
        "workspaces": [
            {
                "label": label,
                "url": _url(module, page),
                "current": page == current,
                "exact": page == current and top,
            }
            for page, label in pages
        ],
    }


def _page(request, template, module, groups, context, *, status=200, current=""):
    context = {
        "module": module,
        "subject_kind": scope_for_module(module).kind,
        "cya_module_nav": module_nav(module, groups, current, top=context.get("top", False)),
        "can_manage_rules": rules.GROUP in groups,
        "can_manage_contracts": "contracts" in groups,
        "can_record_work": "record_work" in groups,
        "saved": request.method == "GET" and request.GET.get("saved") == "1",
        **context,
    }
    return render(request, f"maintenance/{template}.html", context, status=status)


def _save(request, user, command, *, refused=None, result_of=None, **values):
    """Run one change. (result, None), or (None, (status, message, refusal or None)).

    ``refused`` words a refusal for the page; without it, one of a rule or template.
    ``result_of`` is given the whole result of a command that ran.
    """
    operation_id = admin_pages.operation_id_from(request)
    if operation_id is None:
        return None, (400, forms.REFUSALS["INVALID_RULE"], None)
    ids = {**admin_pages.context_ids(user), "operation_id": operation_id}
    try:
        result = command(**values, **ids)
    except CommandRefused as refusal:
        return None, (refused or _refusal)(refusal)
    except OperationConflict:
        return None, (409, forms.REFUSALS["INVALID_RULE"], None)
    except admin_pages.UNAVAILABLE as error:
        logger.error("maintenance change unavailable (%s)", type(error).__name__)
        return None, (503, UNAVAILABLE, None)
    if result.operation_reused:
        return None, (409, forms.REFUSALS["INVALID_RULE"], None)
    if result_of is not None:
        result_of(result)
    return result.body, None


def _refusal(refusal):
    status = 409 if refusal.reason_code in forms.CONFLICTS else 400
    return status, forms.refusal_text(refusal.reason_code, refusal.field), refusal


def _forbidden(request):
    return render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)


def _revision(request):
    value = request.POST.get("revision", "")
    return int(value) if value.isascii() and value.isdigit() and len(value) < 10 else -1


def _item_row(item):
    label, tone = forms.STATE_LABELS[item.state]
    return {
        "rule_id": item.version.rule_id,
        "name": item.version.name,
        "subject": item.subject,
        "state": item.state,
        "label": label,
        "tone": tone,
        "interval": forms.interval_text(item.version),
        "parts": forms.part_rows(item.result) if item.result else (),
    }


def _can_manage_access(user):
    return admin_pages.can(user, navigation.roles_for(user), ACCESS_ACTION)


def _subject(user, scope, subject_id):
    found = scope.subjects(str(user.organization_id), [str(subject_id)])
    if not found:
        raise Http404
    return found[0]


def _latest(organization_id, scope, subject_ids):
    """{subject id: its latest readings, for the hint beside a starting reading}."""
    if not scope.has_readings:
        return {subject_id: {} for subject_id in subject_ids}
    return {
        subject_id: {
            name: {"text": forms.amount_text(row.value, row.unit), "at": row.at, "unit": row.unit}
            for name, row in latest.items()
        }
        for subject_id, latest in latest_readings(organization_id, subject_ids).items()
    }


# Daily work


@never_cache
@require_GET
def due_list(request, module):
    """Every active rule of an active subject, the most urgent first (MDUE-7)."""
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module)
    if refused:
        return refused
    rows = [_item_row(item) for item in due_items(user.organization, scope=scope)]
    subjects = {str(row["subject"].pk): row["subject"].display_name for row in rows}
    # A vehicle has no place of its own. A place the user may not see is named as in the asset pages.
    places = {}
    if scope.kind == "asset":
        found = asset_contexts(user, list(subjects))
        places = {asset_id: record.place_label for asset_id, record in found.items()}
    names = sorted({row["name"] for row in rows}, key=str.casefold)
    chosen = {name: request.GET.get(name, "") for name in ("state", scope.kind, "rule", "place")}
    shown = [
        row
        for row in rows
        if (not chosen["state"] or row["state"] == chosen["state"])
        and (not chosen[scope.kind] or str(row["subject"].pk) == chosen[scope.kind])
        and (not chosen["rule"] or row["name"] == chosen["rule"])
        and (not chosen["place"] or places.get(str(row["subject"].pk)) == chosen["place"])
    ]
    page = Paginator(shown, PAGE_SIZE).get_page(request.GET.get("page"))
    filters = request.GET.copy()
    filters.pop("page", None)
    context = {
        "title": MODULE_LABELS[module],
        "top": True,
        "page": page,
        "total": len(rows),
        "found": len(shown),
        "chosen": chosen,
        "chosen_subject": chosen[scope.kind],
        "filtered": any(chosen.values()),
        "filter_query": filters.urlencode(),
        "states": [
            (state, forms.STATE_LABELS[state][0], sum(row["state"] == state for row in rows))
            for state in STATES
        ],
        "subjects": sorted(subjects.items(), key=lambda pair: pair[1].casefold()),
        "names": names,
        "places": sorted(set(places.values()), key=str.casefold),
        "can_manage_access": _can_manage_access(user),
        "any_subject": bool(rows)
        or bool(scope.subjects(str(user.organization_id), active_only=True)),
        # An asset is added by whoever may manage equipment, a vehicle by its own permission.
        "can_add_subjects": "manage_equipment" in groups
        if scope.kind == "asset"
        else admin_pages.can(user, navigation.roles_for(user), "manage_vehicles"),
    }
    return _page(request, "due_list", module, groups, context)


@never_cache
@require_GET
def vehicles(request):
    module = VEHICLE_MAINTENANCE
    user, groups, refused = _open(request, module)
    if refused:
        return refused
    worst, count = {}, {}
    for item in due_items(user.organization):
        key = str(item.subject.pk)
        worst.setdefault(key, item.state)
        count[key] = count.get(key, 0) + 1
    fleet = VEHICLE_SCOPE.subjects(str(user.organization_id))
    rows = []
    for vehicle in sorted(fleet, key=lambda vehicle: not vehicle.active):
        state = worst.get(str(vehicle.pk))
        label, tone = forms.STATE_LABELS[state] if state else ("No rules", "neutral")
        if not vehicle.active:
            label, tone = "Inactive", "neutral"
        rows.append(
            {
                "vehicle": vehicle,
                "label": label,
                "tone": tone,
                "rules": count.get(str(vehicle.pk), 0) if vehicle.active else None,
            }
        )
    context = {
        "title": "Vehicles",
        "top": True,
        "rows": rows,
        "can_manage_vehicles": admin_pages.can(user, navigation.roles_for(user), "manage_vehicles"),
    }
    return _page(request, "vehicles", module, groups, context, current="vehicles")


@never_cache
@require_GET
def subject(request, module, subject_id):
    """One vehicle or asset: its rules, and ways to its work and readings."""
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module)
    if refused:
        return refused
    found = _subject(user, scope, subject_id)
    items = subject_items(user.organization, scope, str(found.pk))
    contract_rows = []
    if "contracts" in groups:
        day = timezone.now().astimezone(ZoneInfo(user.organization.station_zone)).date()
        contract_rows = [
            {
                "name": one.name,
                "kind": "Warranty" if one.kind == "WARRANTY" else "Service contract",
                "url": _url(module, "contract", one.id),
            }
            for one in contract_commands.contracts_in_force(user, scope, str(found.pk), day)
        ]
    context = {
        "title": found.display_name,
        "subject": found,
        "rows": [_item_row(item) for item in items if item.version.active],
        "ended": [_item_row(item) for item in items if not item.version.active],
        "has_readings": scope.has_readings,
        "latest": _latest(str(user.organization_id), scope, [str(found.pk)])[str(found.pk)],
        "contracts": contract_rows,
        "contracts_url": _url(module, "contracts"),
    }
    return _page(request, "subject", module, groups, context, current=f"{scope.kind}s")


def vehicle(request, vehicle_id):
    return subject(request, VEHICLE_MAINTENANCE, vehicle_id)


def about_subject(view):
    """For a page whose route names its subject: ``vehicle_id`` or ``subject_id``."""

    @wraps(view)
    def page(request, module, **route):
        (subject_id,) = route.values()
        return view(request, module, subject_id)

    return page


def subject_items(organization, scope, subject_id):
    """Every rule of one subject with what it is due for, ended ones last."""
    return rule_items(organization, scope=scope, subject_ids={subject_id})


def _rule_or_404(user, scope, rule_id):
    version = rules.current_version(str(user.organization_id), str(rule_id), scope)
    if version is None:
        raise Http404
    return version, _subject(user, scope, scope.of(version.rule))


def _history_row(version):
    label = {
        "CREATED": "Added",
        "CHANGED": "Changed",
        "ENDED": "Ended",
        "RESTARTED": "Restarted",
    }[version.event]
    return {
        "event": label,
        "version": version,
        "interval": forms.interval_text(version),
        "details": forms.detail_text(version),
        "who": version.actor_user.display_name or version.actor_user.email,
        "start_odometer": version.start_odometer is not None
        and forms.amount_text(version.start_odometer, version.start_odometer_unit),
        "start_hours": version.start_hours is not None
        and forms.amount_text(version.start_hours, "engine_hours"),
    }


@never_cache
@require_http_methods(["GET", "POST"])
def rule(request, module, rule_id):
    """One rule: what it says, what is due, its history; and ending it."""
    scope = scope_for_module(module)
    ending = request.method == "POST"
    user, groups, refused = _open(request, module, rules.GROUP if ending else "view")
    if refused:
        return refused
    version, subject = _rule_or_404(user, scope, rule_id)
    status, error, problem = 200, None, None
    if ending:
        try:
            body, failed = _save(
                request,
                user,
                rules.end_rule,
                scope=scope,
                rule_id=str(rule_id),
                expected_revision=_revision(request),
                reason=request.POST.get("reason", ""),
            )
        except CommandDenied:
            return _forbidden(request)
        if body is not None:
            return HttpResponseRedirect(_url(module, "rule", rule_id) + "?saved=1")
        status, error, problem = failed
        version, subject = _rule_or_404(user, scope, rule_id)
    item = next(
        item
        for item in subject_items(user.organization, scope, str(subject.pk))
        if item.version.rule_id == version.rule_id
    )
    context = {
        "title": version.name,
        "subject": subject,
        "version": version,
        "row": _item_row(item),
        "details": forms.detail_text(version),
        "history": [_history_row(row) for row in rule_history(user.organization_id, rule_id)],
        "error": error,
        "error_field": problem.field if problem else None,
        "reason": request.POST.get("reason", "") if ending else "",
        "operation_id": admin_pages.new_operation_id(),
    }
    return _page(request, "rule", module, groups, context, status=status, current=f"{scope.kind}s")


def _rule_form(request, module, groups, context, failed=None, *, current):
    """The one form of a rule or template, with what was typed when it was refused."""
    status, error, refusal = failed or (200, None, None)
    field = refusal.field if refusal else None
    if refusal and refusal.reason_code == "VEHICLE_UNIT":
        field = "distance_amount"
    elif refusal and refusal.reason_code == "READING_IN_FUTURE":
        field = "start_on"
    context = {
        "module": module,
        "usage": module == VEHICLE_MAINTENANCE,
        "time_units": forms.TIME_LABELS,
        "distance_units": tuple(forms.DISTANCE_LABELS.items()),
        "error": error,
        "error_field": field,
        "operation_id": admin_pages.new_operation_id(),
        **context,
    }
    # Taking a template out of use sends no rule text, so the stored one stays in the form.
    if failed and "name" in request.POST:
        context["form"] = forms.posted_values(request.POST)
    return _page(request, "rule_form", module, groups, context, status=status, current=current)


def _read_rule(request):
    """((text, start), None) from the form, or (None, the refusal to show)."""
    try:
        return (forms.read_text(request.POST), forms.read_start(request.POST)), None
    except rules.RuleRefused as refusal:
        return None, _refusal(refusal)


@never_cache
@require_http_methods(["GET", "POST"])
@about_subject
def new_rule(request, module, subject_id):
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, rules.GROUP)
    if refused:
        return refused
    subject, failed = _subject(user, scope, subject_id), None
    latest = _latest(str(user.organization_id), scope, [str(subject.pk)])[str(subject.pk)]
    if request.method == "POST":
        read, failed = _read_rule(request)
        if read:
            try:
                body, failed = _save(
                    request,
                    user,
                    rules.create_rule,
                    **{scope.column: str(subject.pk)},
                    text=read[0],
                    start=read[1],
                )
            except CommandDenied:
                return _forbidden(request)
            if body is not None:
                rule_id = body["rules"][0]["rule_id"]
                return HttpResponseRedirect(_url(module, "rule", rule_id) + "?saved=1")
    context = {
        "title": "Add a rule",
        "subject": subject,
        "latest": latest,
        "form": {"distance_unit": latest.get("odometer", {}).get("unit", "mi")},
        "starting": True,
        "submit": "Add the rule",
        "back": _url(module, scope.kind, subject.pk),
        "back_label": subject.display_name,
    }
    return _rule_form(request, module, groups, context, failed, current=f"{scope.kind}s")


@never_cache
@require_http_methods(["GET", "POST"])
def change_rule(request, module, rule_id):
    """Change an active rule, or restart an ended one with a new starting point (MRL-7)."""
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, rules.GROUP)
    if refused:
        return refused
    version, subject = _rule_or_404(user, scope, rule_id)
    failed = None
    if request.method == "POST":
        read, failed = _read_rule(request)
        if read:
            values = {
                "scope": scope,
                "rule_id": str(rule_id),
                "expected_revision": _revision(request),
                "text": read[0],
                "start": read[1],
            }
            command = rules.change_rule if version.active else rules.restart_rule
            try:
                body, failed = _save(request, user, command, **values)
            except CommandDenied:
                return _forbidden(request)
            if body is not None:
                return HttpResponseRedirect(_url(module, "rule", rule_id) + "?saved=1")
    form = forms.form_values(rules.text_of(version), rules.start_of(version))
    if not version.active:
        # A restart counts from a new point, so the old one is not offered.
        form.update(start_on="", start_odometer="", start_hours="")
    context = {
        "title": f"{'Change' if version.active else 'Restart'} {version.name}",
        "subject": subject,
        "latest": _latest(str(user.organization_id), scope, [str(subject.pk)])[str(subject.pk)],
        "form": form,
        "starting": True,
        # After a refusal the page keeps the revision it was opened with.
        "revision": _revision(request) if failed else version.revision,
        "submit": "Save the change" if version.active else "Restart the rule",
        "back": _url(module, "rule", rule_id),
        "back_label": version.name,
    }
    return _rule_form(request, module, groups, context, failed, current=f"{scope.kind}s")


# Setup: templates and warnings


def _templates(user, module):
    """The newest revision of every template of the module, those in use first."""
    newest = {}
    rows = MaintenanceTemplate.objects.filter(
        organization_id=user.organization_id, module=module
    ).order_by("revision")
    for row in rows:
        newest[row.template_key] = row
    return sorted(newest.values(), key=lambda row: (not row.active, row.name.casefold(), row.pk))


def _margin_values(margins):
    return {
        name: forms.plain(getattr(margins, name)) for name in rules.Margins.__dataclass_fields__
    }


@never_cache
@require_http_methods(["GET", "POST"])
def setup(request, module):
    """The module's rule templates and the agency's warning margins (MRL-1, MRL-8)."""
    user, groups, refused = _open(request, module, rules.GROUP)
    if refused:
        return refused
    usage = module == VEHICLE_MAINTENANCE
    status, error, refusal = 200, None, None
    if request.method == "POST":
        try:
            days = forms.whole(request.POST, "time_margin_days")
            names = ("margin_mi", "margin_km", "margin_hours") if usage else ()
            margins = rules.Margins(
                -1 if days is None else days,
                **{name: forms.number(request.POST, name) for name in names},
            )
            body, failed = _save(
                request,
                user,
                rules.set_margins,
                module=module,
                expected_revision=_revision(request),
                margins=margins,
            )
        except rules.RuleRefused as wrong:
            body, failed = None, _refusal(wrong)
        except CommandDenied:
            return _forbidden(request)
        if body is not None:
            return HttpResponseRedirect(_url(module, "setup") + "?saved=1")
        status, error, refusal = failed
    revision, margins = rules.current_margins(str(user.organization_id), module)
    values = _margin_values(margins)
    if error:
        values = {name: request.POST.get(name, "") for name in values}
        revision = _revision(request)
    context = {
        "title": "Templates and warnings",
        "top": True,
        "usage": usage,
        "templates": [
            {
                "row": row,
                "interval": forms.interval_text(row),
                "url": _url(module, "template", row.template_key),
                "apply_url": _url(module, "apply", row.template_key) if row.active else None,
            }
            for row in _templates(user, module)
        ],
        "new_url": _url(module, "template-new"),
        "can_manage_access": _can_manage_access(user),
        "margins": values,
        "revision": revision,
        "error": error,
        "error_field": refusal.field if refusal else None,
        "operation_id": admin_pages.new_operation_id(),
    }
    return _page(request, "setup", module, groups, context, status=status, current="setup")


@never_cache
@require_http_methods(["GET", "POST"])
def new_template(request, module):
    user, groups, refused = _open(request, module, rules.GROUP)
    if refused:
        return refused
    failed = None
    if request.method == "POST":
        try:
            text = forms.read_text(request.POST)
            body, failed = _save(request, user, rules.create_template, module=module, text=text)
        except rules.RuleRefused as refusal:
            body, failed = None, _refusal(refusal)
        except CommandDenied:
            return _forbidden(request)
        if body is not None:
            return HttpResponseRedirect(_url(module, "setup") + "?saved=1")
    context = {
        "title": "Add a template",
        "form": {"distance_unit": "mi"},
        "submit": "Add the template",
        "back": _url(module, "setup"),
        "back_label": "Templates and warnings",
    }
    return _rule_form(request, module, groups, context, failed, current="setup")


def _template_or_404(user, module, template_id):
    template = rules.current_template(str(user.organization_id), module, str(template_id))
    if template is None:
        raise Http404
    return template


@never_cache
@require_http_methods(["GET", "POST"])
def template(request, module, template_id):
    """Change a template, or take it out of use and back."""
    user, groups, refused = _open(request, module, rules.GROUP)
    if refused:
        return refused
    row, failed = _template_or_404(user, module, template_id), None
    if request.method == "POST":
        values = {
            "module": module,
            "template_id": str(template_id),
            "expected_revision": _revision(request),
        }
        try:
            if request.POST.get("stage") == "active":
                active = request.POST.get("active") == "1"
                body, failed = _save(
                    request, user, rules.set_template_active, active=active, **values
                )
            else:
                text = forms.read_text(request.POST)
                body, failed = _save(request, user, rules.change_template, text=text, **values)
        except rules.RuleRefused as refusal:
            body, failed = None, _refusal(refusal)
        except CommandDenied:
            return _forbidden(request)
        if body is not None:
            return HttpResponseRedirect(_url(module, "setup") + "?saved=1")
    form = forms.form_values(rules.text_of(row))
    context = {
        "title": f"Change {row.name}",
        "template": row,
        "form": form,
        "revision": _revision(request) if failed else row.revision,
        "active_operation_id": admin_pages.new_operation_id(),
        "submit": "Save the template",
        "back": _url(module, "setup"),
        "back_label": "Templates and warnings",
    }
    response = _rule_form(request, module, groups, context, failed, current="setup")
    return response


@never_cache
@require_http_methods(["GET", "POST"])
def apply_template(request, module, template_id):
    """Choose vehicles or assets, then give each its starting point; all get a rule, or none."""
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, rules.GROUP)
    if refused:
        return refused
    row = _template_or_404(user, module, template_id)
    if not row.active:
        raise Http404
    posted = request.method == "POST"
    chosen = (request.POST if posted else request.GET).getlist(scope.kind)
    fleet = {
        str(subject.pk): subject
        for subject in scope.subjects(str(user.organization_id), active_only=True)
    }
    context = {
        "title": f"Apply {row.name}",
        "template": row,
        "interval": forms.interval_text(row),
        "back": _url(module, "setup"),
        "form_url": _url(module, "apply", template_id),
        "limit": rules.MAX_TARGETS,
        "usage": scope.has_readings,
    }
    picked = [subject_id for subject_id in fleet if subject_id in set(chosen)]
    status, error, wrong = 200, None, {}
    if posted and len(picked) != len(chosen):
        status, error = 409, CHOOSE_AGAIN.format(kind=scope.kind)
        picked = []
    elif len(picked) > rules.MAX_TARGETS:
        status, error, picked = 400, forms.REFUSALS["TARGET_COUNT"], []
    if not picked:
        if chosen and not error or (request.GET.get("choose") == "1" and not chosen):
            status, error = 400, f"Choose at least one {scope.kind}."
        context.update(fleet=list(fleet.values()), error=error)
        return _page(
            request, "apply_choose", module, groups, context, status=status, current="setup"
        )

    latest = _latest(str(user.organization_id), scope, picked)
    other_unit = {
        subject_id: latest[subject_id]["odometer"]["unit"]
        for subject_id in picked
        if row.distance_unit
        and latest[subject_id].get("odometer", {}).get("unit") not in (None, row.distance_unit)
    }
    if posted:
        targets = []
        for subject_id in picked:
            try:
                targets.append(_target(request.POST, subject_id, other_unit.get(subject_id)))
            except rules.RuleRefused as refusal:
                wrong[subject_id] = forms.refusal_text(refusal.reason_code, refusal.field)
        if wrong:
            status, error = 400, forms.REFUSALS["TARGETS_REFUSED"]
        else:
            try:
                body, failed = _save(
                    request,
                    user,
                    rules.apply_template,
                    scope=scope,
                    template_id=str(template_id),
                    expected_revision=_revision(request),
                    targets=targets,
                )
            except CommandDenied:
                return _forbidden(request)
            if body is not None:
                return HttpResponseRedirect(_url(module) + "?saved=1")
            status, error, refusal = failed
            if refusal and refusal.targets:
                error = forms.REFUSALS["TARGETS_REFUSED"]
                wrong = {
                    subject_id: forms.refusal_text(code)
                    for subject_id, code in refusal.targets.items()
                }
    fields = ("start_on", "start_odometer", "start_hours", "distance", "distance_margin")
    context.update(
        rows=[
            {
                "subject": fleet[subject_id],
                "latest": latest[subject_id],
                "other_unit": other_unit.get(subject_id),
                "other_unit_label": forms.DISTANCE_LABELS.get(other_unit.get(subject_id)),
                "error": wrong.get(subject_id),
                "form": {
                    name: request.POST.get(f"{name}-{subject_id}", "") if posted else ""
                    for name in fields
                },
            }
            for subject_id in picked
        ],
        error=error,
        revision=_revision(request) if posted else row.revision,
        operation_id=admin_pages.new_operation_id(),
        template_unit=forms.DISTANCE_LABELS.get(row.distance_unit),
    )
    return _page(request, "apply", module, groups, context, status=status, current="setup")


def _target(post, subject_id, other_unit):
    start = forms.read_start(post, f"-{subject_id}")
    if other_unit is None:
        return rules.Target(subject_id, start)
    amount = forms.number(post, f"distance-{subject_id}", "distance_amount")
    if amount is None:
        raise rules.RuleRefused("INVALID_RULE", "distance_amount")
    margin = forms.number(post, f"distance_margin-{subject_id}", "distance_margin")
    return rules.Target(subject_id, start, amount, other_unit, margin)
