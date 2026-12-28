"""Work done on a vehicle or an asset, and a vehicle's meter readings (SPEC 19.0.0 §11.5).

Daily work, for anyone with a permission of the module; recording needs the record-work group.
Views of work take the module from their route; an asset's work has no readings.
The commands decide again what may be done: a page only leaves out what would be refused.
"""

from zoneinfo import ZoneInfo

from django.core.paginator import Paginator
from django.http import Http404, HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.authorization.policy import Role
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused
from cya.deficiencies.record_uploads import FILE_WARNING
from cya.maintenance import contract_links, contracts, files, problems, rule_forms
from cya.maintenance import readings as reading_commands
from cya.maintenance import work as commands
from cya.maintenance import work_forms as forms
from cya.maintenance.costs import GROUP as COSTS
from cya.maintenance.costs import NOTHING, costs_of, from_json
from cya.maintenance.models import MaintenanceWorkDraft, MaintenanceWorkVersion
from cya.maintenance.rule_pages import (
    _forbidden,
    _latest,
    _open,
    _page,
    _revision,
    _save,
    _subject,
    _url,
    about_subject,
    subject_items,
)
from cya.maintenance.rules import UNSET_NAME, version_names
from cya.maintenance.subjects import VEHICLE_SCOPE, scope_for_module
from cya.maintenance.vehicles import problems as vehicle_problems
from cya.maintenance.vehicles import readings_history
from cya.maintenance.vendors import service_vendors, vendor_names
from cya.shell import navigation

RECORD = reading_commands.GROUP
PAGE_SIZE = 50
NO_FAILURE = (200, None, None)
NEEDS_READING = "A chosen rule needs a reading. Add it, or confirm below that there is none."
METHODS = require_http_methods(["GET", "POST"])


def _who(user):
    return user.display_name or user.email


def _back(scope, page, *args, saved=True):
    return HttpResponseRedirect(_url(scope.module, page, *args) + ("?saved=1" if saved else ""))


def _enter(request, scope):
    """Open a page anyone with the module may read, and only a recorder may post to."""
    return _open(request, scope.module, RECORD if request.method == "POST" else "view")


def _text(value, unit):
    return rule_forms.amount_text(value, unit)


def _performer(record, names):
    """Who did it: the vendor's name today, or the text."""
    if record.vendor_id:
        return names.get(str(record.vendor_id), UNSET_NAME)
    return record.performed_by


# The form of a draft, of new work and of a correction


def _vendor_choices(organization_id, chosen, kept):
    """Vendors in use, and the one the record already names, whatever became of it (MVN-1)."""
    rows = [
        {"id": row["id"], "name": row["name"]}
        for row in service_vendors(organization_id)
        if row["active"]
    ]
    if kept and kept not in {row["id"] for row in rows}:
        for vendor_id, name in vendor_names(organization_id, [kept]).items():
            rows.append({"id": vendor_id, "name": f"{name} (no longer in use)"})
    return [{**row, "chosen": row["id"] == chosen} for row in rows]


def _rule_choices(user, scope, subject_id, chosen):
    """Active rules, with what is due first, and the ended ones that the record already names."""
    rows = []
    for item in subject_items(user.organization, scope, subject_id):
        rule_id = str(item.version.rule_id)
        if item.version.active or rule_id in chosen:
            rows.append(
                {
                    "id": rule_id,
                    "version": item.version,
                    "name": item.version.name,
                    "state": rule_forms.STATE_LABELS[item.state][0],
                    "checked": rule_id in chosen,
                }
            )
    return rows


def _work_form(
    request,
    user,
    groups,
    scope,
    subject,
    form,
    failed,
    context,
    *,
    kept=(),
    costs=NOTHING,
    vendor=None,
):
    """``kept`` names the meters that the work already has a reading for.

    ``costs`` and ``vendor`` are those the record has now.
    """
    status, error, refused = failed
    posted = request.method == "POST"
    cost_form = forms.cost_values(costs) if COSTS in groups else None
    if posted and "description" in request.POST:
        form = forms.posted_values(request.POST)
        if cost_form and request.POST.get("costs_shown") == "1":
            cost_form = forms.posted_costs(request.POST)
    latest = _latest(str(user.organization_id), scope, [str(subject.pk)])[str(subject.pk)]
    if not form.get("odometer_unit"):
        form["odometer_unit"] = latest.get("odometer", {}).get("unit", "mi")
    choices = _rule_choices(user, scope, str(subject.pk), form["rules"])
    context = {
        "subject": subject,
        "has_readings": scope.has_readings,
        "form": form,
        "costs": cost_form,
        "vendors": _vendor_choices(str(user.organization_id), form.get("vendor"), vendor),
        "kinds": forms.KIND_LABELS,
        "distance_units": tuple(rule_forms.DISTANCE_LABELS.items()),
        "latest": latest,
        "choices": choices,
        "adds": [kind for kind in forms.METERS if kind not in kept] if scope.has_readings else [],
        "confirmations": forms.confirmations(request.POST, refused) if posted else (),
        "missing": forms.missing_readings(
            [row["version"] for row in choices if row["checked"]],
            {*kept, *(kind for kind in forms.METERS if form.get(kind))},
        )
        if error == NEEDS_READING
        else (),
        **_contract_form_context(user, groups, scope, subject, form, context),
        "error": error,
        "error_field": getattr(refused, "field", None),
        "operation_id": admin_pages.new_operation_id(),
        **context,
    }
    return _page(
        request, "work_form", scope.module, groups, context, status=status, current="work-list"
    )


def _contract_form_context(user, groups, scope, subject, form, page_context):
    """Show only projected contracts in force on the work date, in this module."""
    if page_context.get("title") != "Record work" or "contracts" not in groups:
        return {
            "can_manage_contracts": False,
            "contract_rows": (),
            "contract_date_invalid": False,
        }
    try:
        performed_at = forms.instant(form, "performed_at")
    except CommandRefused:
        return {
            "can_manage_contracts": True,
            "contract_rows": (),
            "contract_date_invalid": True,
        }
    if performed_at is None:
        return {
            "can_manage_contracts": True,
            "contract_rows": (),
            "contract_date_invalid": True,
        }
    day = performed_at.astimezone(ZoneInfo(user.organization.station_zone)).date()
    return {
        "can_manage_contracts": True,
        "contract_rows": [
            {
                "name": view.name,
                "kind": "Warranty" if view.kind == "WARRANTY" else "Service contract",
                "number": view.number,
                "url": _url(scope.module, "contract", view.id),
            }
            for view in contracts.contracts_in_force(user, scope, str(subject.pk), day)
        ],
        "contract_date_invalid": False,
    }


def _without_reading(request, user, scope, subject, text, kept=()):
    """The MWK-5 warning, once, before work that leaves a chosen rule's usage unknown."""
    if request.POST.get("without_reading") == "1" or not text.rule_ids:
        return None
    chosen = [
        item.version
        for item in subject_items(user.organization, scope, str(subject.pk))
        if str(item.version.rule_id) in text.rule_ids
    ]
    if forms.missing_readings(chosen, {*kept, *text.readings}):
        return 409, NEEDS_READING, None
    return None


def _submit(request, user, scope, subject, *, draft=None):
    """Post the work or save the draft: (the answer to send, None), or (None, what failed)."""
    known = {scope.column: str(subject.pk)}
    if request.POST.get("do") == "parts":  # the same form with more part lines; nothing is saved
        return None, NO_FAILURE
    if draft is not None:
        known.update(draft_id=str(draft.pk), expected_revision=_revision(request))
    try:
        text = forms.read_work(
            request.POST, stored_at=draft.performed_at if draft is not None else None
        )
        known["costs"] = forms.read_costs(request.POST)
    except CommandRefused as refused:
        return None, forms.refusal(refused)
    if request.POST.get("do") == "draft":
        body, failed = _save(
            request,
            user,
            commands.save_draft,
            refused=forms.refusal,
            text=text,
            **known,
        )
        return (_back(scope, "draft", body["draft_id"]), None) if body else (None, failed)
    warning = _without_reading(request, user, scope, subject, text)
    if warning:
        return None, warning
    body, failed = _save(
        request,
        user,
        commands.post_work,
        refused=forms.refusal,
        text=text,
        confirm=forms.confirmed(request.POST),
        **known,
    )
    return (_back(scope, "work", body["work_id"]), None) if body else (None, failed)


@never_cache
@METHODS
@about_subject
def new_work(request, module, subject_id):
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, RECORD)
    if refused:
        return refused
    subject, failed = _subject(user, scope, subject_id), None
    if request.method == "POST":
        try:
            answer, failed = _submit(request, user, scope, subject)
        except CommandDenied:
            return _forbidden(request)
        if answer:
            return answer
    form = {
        "kind": "PREVENTIVE",
        "performed_at": forms.local_input(timezone.now()),
        "rules": request.GET.getlist("rule"),
        "replace": [],
    }
    context = {"title": "Record work", "back": _url(module, scope.kind, subject.pk)}
    return _work_form(request, user, groups, scope, subject, form, failed or NO_FAILURE, context)


@never_cache
@METHODS
def draft(request, module, draft_id):
    """Open work: change it, post it or cancel it. A closed draft only says what became of it."""
    scope = scope_for_module(module)
    user, groups, refused = _enter(request, scope)
    if refused:
        return refused
    found = _draft_or_404(user, scope, draft_id)
    failed = None
    if request.method == "POST":
        subject = _subject(user, scope, scope.of(found))
        try:
            if request.POST.get("do") == "cancel":
                body, failed = _save(
                    request,
                    user,
                    commands.cancel_draft,
                    scope=scope,
                    refused=forms.refusal,
                    draft_id=str(draft_id),
                    expected_revision=_revision(request),
                )
                answer = _back(scope, "work-list") if body else None
            else:
                answer, failed = _submit(request, user, scope, subject, draft=found)
        except CommandDenied:
            return _forbidden(request)
        if answer:
            return answer
    return draft_page(request, user, groups, scope, draft_id, failed)


def _draft_or_404(user, scope, draft_id):
    found = commands.current_draft(str(user.organization_id), str(draft_id), scope)
    if found is None:
        raise Http404
    return found


def draft_page(request, user, groups, scope, draft_id, failed=None, *, file_failed=None):
    """The draft with what failed: a change of it, or one of its files (``file_pages``)."""
    found = _draft_or_404(user, scope, draft_id)
    subject = _subject(user, scope, scope.of(found))
    status, error, wrong = failed or file_failed or NO_FAILURE
    costs = from_json(found.costs) if COSTS in groups else NOTHING
    context = {
        "title": "Draft work",
        "draft": found,
        "back": _url(scope.module, "work-list"),
        # After a refusal the page keeps the revision it was opened with.
        "revision": _revision(request) if failed else found.revision,
        "cancel_operation_id": admin_pages.new_operation_id(),
    }
    if found.state != "POSTED":  # then the work record shows them
        context["files"] = _files(
            request, user, groups, scope, draft_id=str(found.pk), open_record=found.state == "OPEN"
        )
    if found.state != "OPEN" or RECORD not in groups:
        text = commands.draft_text(found)
        context.update(
            subject=subject,
            text=text,
            kind=dict(forms.KIND_LABELS)[text.kind],
            error=error,
            readings=_draft_readings(text),
            performer=_performer(found, vendor_names(str(user.organization_id), [found.vendor_id])),
            may_see_costs=COSTS in groups,
            costs=forms.costs_shown(costs),
        )
        return _page(
            request, "draft", scope.module, groups, context, status=status, current="work-list"
        )
    form = forms.form_values(commands.draft_text(found))
    return _work_form(
        request,
        user,
        groups,
        scope,
        subject,
        form,
        (status, error, wrong),
        context,
        costs=costs,
        vendor=found.vendor_id,
    )


def _draft_readings(text):
    rows = []
    if "odometer" in text.readings:
        rows.append(("Odometer", _text(*text.readings["odometer"])))
    if "hours" in text.readings:
        rows.append(("Engine hours", _text(text.readings["hours"], "engine_hours")))
    return rows


def _work_or_404(user, scope, work_id):
    version = commands.current_work(str(user.organization_id), str(work_id), scope)
    if version is None:
        raise Http404
    return version, _subject(user, scope, scope.of(version.work))


def _work_readings(user, version):
    """The readings of the work as they are now, one row for each meter it names."""
    organization_id = str(user.organization_id)
    current = commands.readings_of(organization_id, version)
    rows = []
    for kind, label in forms.METERS.items():
        first = getattr(version, f"{kind}_reading_id")
        if not first:
            continue
        row = current.get(kind)
        rows.append(
            {
                "kind": kind,
                "label": label,
                "id": row.root_id if row else first,
                "text": _text(row.value, row.unit) if row else None,
                "value": rule_forms.plain(row.value) if row else "",
                "unit": row.unit if row else "",
                "taken_at": row.taken_at if row else None,
                "other_time": bool(row) and row.taken_at != version.performed_at,
                "mine": bool(row) and row.author_id == str(user.pk),
            }
        )
    return rows


@never_cache
@METHODS
def work(request, module, work_id):
    """One work record with its history; voiding it, and its links to problems."""
    scope = scope_for_module(module)
    user, groups, refused = _enter(request, scope)
    if refused:
        return refused
    _work_or_404(user, scope, work_id)
    failed, action = None, request.POST.get("do", "")
    if request.method == "POST":
        try:
            body, failed = _change_work(request, user, scope, str(work_id), action)
        except CommandDenied:
            return _forbidden(request)
        if body:
            return _back(scope, "work", work_id)
    return work_page(request, user, groups, scope, work_id, failed)


def work_page(request, user, groups, scope, work_id, failed=None, *, file_failed=None):
    """The work record with what failed: a change of it, or one of its files (``file_pages``)."""
    version, subject = _work_or_404(user, scope, work_id)
    status, error, wrong = failed or file_failed or NO_FAILURE
    organization_id = str(user.organization_id)
    linked, linkable = _problem_rows(user, scope, organization_id, str(work_id), str(subject.pk))
    history = _work_history(organization_id, str(work_id), costs=COSTS in groups)
    contract_rows, available_contracts = [], []
    if "contracts" in groups:
        linked_contracts = contract_links.contracts_of_work(user, scope, str(work_id))
        linked_ids = {view.id for view in linked_contracts}
        contract_rows = [
            {
                "id": view.id,
                "kind": "Warranty" if view.kind == "WARRANTY" else "Service contract",
                "name": view.name,
                "number": view.number,
                "url": _url(scope.module, "contract", view.id),
                "operation_id": admin_pages.new_operation_id(),
            }
            for view in linked_contracts
        ]
        if RECORD in groups and version.event != "VOIDED":
            available_contracts = [
                {
                    "id": view.id,
                    "kind": "Warranty" if view.kind == "WARRANTY" else "Service contract",
                    "name": view.name,
                    "number": view.number,
                }
                for view in contract_links.contracts_for_work(user, scope, version)
                if view.id not in linked_ids
            ]
    context = {
        "title": "Work record",
        "can_manage_contracts": "contracts" in groups,
        "subject": subject,
        "has_readings": scope.has_readings,
        "version": version,
        "kind": dict(forms.KIND_LABELS)[version.kind],
        "voided": version.event == "VOIDED",
        "readings": _work_readings(user, version),
        "history": history,
        "performer": history[0]["performer"],
        "contracts": contract_rows,
        "can_record_contract_link": RECORD in groups,
        "available_contracts": available_contracts,
        "contract_operation_id": admin_pages.new_operation_id(),
        "may_see_costs": COSTS in groups,
        "costs": history[0]["costs"],
        "rules": version_names(organization_id, commands.rules_of(version)),
        "problems": linked,
        "open_problems": linkable,
        "error": error,
        "error_field": getattr(wrong, "field", None),
        "reason": request.POST.get("reason", "") if failed else "",
        "files": _files(
            request,
            user,
            groups,
            scope,
            work_id=str(work_id),
            open_record=version.event != "VOIDED",
        ),
        "operation_ids": {
            name: admin_pages.new_operation_id() for name in ("void", "link", "unlink")
        },
    }
    return _page(request, "work", scope.module, groups, context, status=status, current="work-list")


def _problem_rows(user, scope, organization_id, work_id, subject_id):
    """(linked problems, those that may be linked), each {id, name, status, reported_at, url}."""

    def of_vehicle(row, named=False):
        return {
            "id": row.pk,
            "name": f"{row.vehicle_name}: {row.summary}" if named else row.summary,
            "status": row.status,
            "reported_at": row.reported_at,
            "url": reverse("deficiencies-detail", args=[row.pk]),
        }

    if scope.kind == "vehicle":
        linked = [of_vehicle(row) for row in problems.problems_of(organization_id, work_id)]
        found = [
            of_vehicle(row) for row in vehicle_problems(organization_id, vehicle_id=subject_id)
        ]
    else:
        linked, found = (
            [{**row, "name": row["summary"]} for row in own]
            + [of_vehicle(row, named=True) for row in vehicles]
            for own, vehicles in (
                problems.problems_of_asset_work(user, work_id),
                problems.open_problems_for_asset_work(user, subject_id),
            )
        )
    taken = {row["id"] for row in linked}
    return linked, [row for row in found if row["id"] not in taken]


def _files(request, user, groups, scope, *, open_record, **owner):
    """The files section of a work record or draft (PHO-11), as this user may see it.

    Someone without costs gets the same section whether or not there is an invoice (MCS-2). So the
    page counts only what they see; the command counts every file and refuses one too many.
    """
    shown, removed = [], []
    viewing_as = getattr(request, "cya_view_as_context", None) is not None
    administrator = Role.ADMINISTRATOR in navigation.roles_for(user)
    for state in files.file_states(str(user.organization_id), **owner):
        may_open = files.may_open(groups, state)
        may_remove = files.may_remove(user, groups, state) and not viewing_as
        if not may_open and not may_remove:  # their own invoice, which they had in hand
            continue
        kind = forms.FILE_LABELS[state.row.stored_file.kind]
        entry = {
            "id": state.row.pk,
            "name": f"{'Invoice' if state.invoice and may_open else kind} {state.row.sequence}",
            "kind": kind,
            "state": state,
            "who": _who(state.row.actor_user),
            "may_open": may_open and not viewing_as,
            "own_only": not may_open,
            "photo": state.row.stored_file.kind == "JPEG",
            "may_remove": may_remove,
            "may_mark": files.may_mark(groups, state)
            and not viewing_as
            and (not state.invoice or COSTS in groups),
            "may_purge": administrator and not state.purged and not viewing_as,
            "operation_ids": {
                name: admin_pages.new_operation_id() for name in ("remove", "mark", "purge")
            },
        }
        if state.removed:
            by = state.removed.actor_user
            entry["removed_by"] = _who(by) if by else "the restore process"
            by = state.purged and state.purged.actor_user
            entry["purged_by"] = _who(by) if by else "the restore process"
        (removed if state.removed else shown).append(entry)
    may_add = open_record and RECORD in groups and not viewing_as
    full = len(shown) >= files.MAX_FILES
    page = "draft-files" if "draft_id" in owner else "work-files"
    return {
        "shown": shown,
        "removed": removed,
        "invoices_shown": COSTS in groups,
        "max": files.MAX_FILES,
        "full": may_add and full,
        "may_add": may_add and not full,
        "add_url": _url(scope.module, page, *owner.values()),
        "operation_id": admin_pages.new_operation_id(),
        "warning": FILE_WARNING,
        "viewing_as": viewing_as,
        "draft": "draft_id" in owner,
    }


def _change_work(request, user, scope, work_id, action):
    problem_id = request.POST.get("problem", "")
    contract_id = request.POST.get("contract", "")
    if action == "void":
        command = commands.void_work
        values = {
            "scope": scope,
            "expected_revision": _revision(request),
            "reason": request.POST.get("reason", ""),
        }
    elif action in ("link", "unlink"):
        command = problems.link_problem if action == "link" else problems.unlink_problem
        values = {"scope": scope, "problem_id": problem_id}
        try:
            commands.canonical_id(problem_id)
        except ValueError:
            return None, forms.refusal(commands.WorkRefused("PROBLEM_NOT_FOUND", "problem"))
    elif action in ("link-contract", "unlink-contract"):
        command = (
            contract_links.link_contract
            if action == "link-contract"
            else contract_links.unlink_contract
        )
        values = {"scope": scope, "contract_id": contract_id}
        try:
            commands.canonical_id(contract_id)
        except ValueError:
            return None, forms.refusal(contracts.ContractRefused("CONTRACT_NOT_FOUND", "contract"))
    else:
        return None, forms.refusal(commands.WorkRefused("INVALID_REQUEST"))
    return _save(request, user, command, refused=forms.refusal, work_id=work_id, **values)


def _work_history(organization_id, work_id, *, costs):
    """Every version, newest first; what each cost only when ``costs`` says so (MCS-2)."""
    versions = list(
        MaintenanceWorkVersion.objects.filter(organization_id=organization_id, work_id=work_id)
        .select_related("actor_user")
        .prefetch_related("rules")
        .order_by("-revision")
    )
    named = {str(link.rule_id) for version in versions for link in version.rules.all()}
    names = {row["id"]: row["name"] for row in version_names(organization_id, named)}
    vendors = vendor_names(organization_id, {version.vendor_id for version in versions})
    found = costs_of(organization_id, [version.pk for version in versions]) if costs else {}
    label = {"POSTED": "Posted", "CORRECTED": "Corrected", "VOIDED": "Voided"}
    return [
        {
            "version": version,
            "event": label[version.event],
            "kind": dict(forms.KIND_LABELS)[version.kind],
            "who": _who(version.actor_user),
            "performer": _performer(version, vendors),
            "costs": forms.costs_shown(found.get(str(version.pk), NOTHING)),
            "rules": sorted(
                names.get(str(link.rule_id), UNSET_NAME) for link in version.rules.all()
            ),
        }
        for version in versions
    ]


@never_cache
@METHODS
def correct_work(request, module, work_id):
    """A new version of posted work (MWK-4), with a reading added or replaced in the same step."""
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, RECORD)
    if refused:
        return refused
    version, subject = _work_or_404(user, scope, work_id)
    if version.event == "VOIDED":
        raise Http404
    failed = None
    has = [row for row in _work_readings(user, version) if row["text"]]
    kept = {row["kind"] for row in has}
    more_parts = request.POST.get("do") == "parts"
    if more_parts:
        failed = NO_FAILURE
    elif request.method == "POST":
        replace = tuple(kind for kind in kept if request.POST.get(f"replace_{kind}") == "1")
        # A reading that stays is not sent on, whatever its field holds.
        given = tuple(kind for kind in forms.METERS if kind not in kept or kind in replace)
        try:
            text = forms.read_work(request.POST, stored_at=version.performed_at, kinds=given)
            failed = _without_reading(request, user, scope, subject, text, kept)
            if not failed:
                body, failed = _save(
                    request,
                    user,
                    commands.correct_work,
                    scope=scope,
                    refused=forms.refusal,
                    work_id=str(work_id),
                    expected_revision=_revision(request),
                    text=text,
                    costs=forms.read_costs(request.POST),
                    reason=request.POST.get("reason", ""),
                    replace=replace,
                    confirm=forms.confirmed(request.POST),
                )
                if body:
                    return _back(scope, "work", work_id)
        except CommandDenied:
            return _forbidden(request)
        except CommandRefused as wrong:
            failed = forms.refusal(wrong)
    form = forms.form_values(
        commands.WorkText(
            version.kind,
            version.performed_at,
            version.description,
            version.performed_by,
            {},
            commands.rules_of(version),
            version.vendor_id,
        )
    )
    for row in has:
        form[row["kind"]] = row["value"]
        if row["kind"] == "odometer":
            form["odometer_unit"] = row["unit"]
    context = {
        "title": "Correct the work",
        "correcting": True,
        "has": has,
        "revision": _revision(request) if failed else version.revision,
        "back": _url(module, "work", work_id),
    }
    costs = NOTHING
    if COSTS in groups:
        costs = costs_of(str(user.organization_id), [version.pk])[str(version.pk)]
    return _work_form(
        request,
        user,
        groups,
        scope,
        subject,
        form,
        failed or NO_FAILURE,
        context,
        kept=kept,
        costs=costs,
        vendor=version.vendor_id,
    )


@never_cache
@require_http_methods(["GET"])
def work_list(request, module):
    """Open drafts first, then posted work, newest first (MWK-2)."""
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module)
    if refused:
        return refused
    organization_id = str(user.organization_id)
    fleet = {str(subject.pk): subject for subject in scope.subjects(organization_id)}
    chosen = request.GET.get(scope.kind, "")
    if chosen not in fleet:
        chosen = ""
    drafts = scope.only(
        MaintenanceWorkDraft.objects.filter(organization_id=organization_id, state="OPEN")
    )
    posted = commands.newest_versions(organization_id, scope).select_related("work")
    if chosen:
        drafts = drafts.filter(**{scope.column: chosen})
        posted = posted.filter(**{f"work__{scope.column}": chosen})
    page = Paginator(posted.order_by("-performed_at", "-work_id"), PAGE_SIZE).get_page(
        request.GET.get("page")
    )
    kinds = dict(forms.KIND_LABELS)
    names = vendor_names(organization_id, {row.vendor_id for row in page})
    context = {
        "title": "Work",
        "top": True,
        "chosen": chosen,
        "subjects": list(fleet.values()),
        "drafts": [
            {"row": row, "subject": fleet[scope.of(row)], "kind": kinds[row.kind]}
            for row in drafts.order_by("-recorded_at", "-pk")
        ],
        "page": page,
        "rows": [
            {
                "row": row,
                "subject": fleet[scope.of(row.work)],
                "kind": kinds[row.kind],
                "voided": row.event == "VOIDED",
                "performer": _performer(row, names),
            }
            for row in page
        ],
    }
    return _page(request, "work_list", module, groups, context, current="work-list")


# Readings


def _reading_row(row):
    label, tone = forms.STATUS_LABELS[row.status]
    return {
        "row": row,
        "label": label,
        "tone": tone,
        "source": forms.SOURCE_LABELS[row.source],
        "text": _text(row.current.value, row.unit),
        "who": _who(row.values[0].actor),
        "ended_by": row.ended_by and _who(row.ended_by),
        "corrections": [
            {
                "was": _text(before.value, row.unit),
                "now": _text(after.value, row.unit),
                "value": after,
                "who": _who(after.actor),
            }
            for before, after in zip(row.values, row.values[1:], strict=False)
        ],
    }


@never_cache
@METHODS
def readings(request, vehicle_id):
    """A vehicle's one history of each meter, whichever module a reading came from (ODO-7)."""
    user, groups, refused = _enter(request, VEHICLE_SCOPE)
    if refused:
        return refused
    subject, failed = _subject(user, VEHICLE_SCOPE, vehicle_id), None
    posted = request.method == "POST"
    if posted:
        try:
            body, failed = _save(
                request,
                user,
                reading_commands.record_readings,
                refused=forms.refusal,
                vehicle_id=str(subject.pk),
                readings=forms.read_readings(request.POST),
                taken_at=forms.instant(request.POST, "taken_at"),
                confirm=forms.confirmed(request.POST, "taken_at"),
            )
            if body:
                return _back(VEHICLE_SCOPE, "readings", vehicle_id)
        except CommandDenied:
            return _forbidden(request)
        except CommandRefused as wrong:
            failed = forms.refusal(wrong)
    status, error, wrong = failed or NO_FAILURE
    meter = request.GET.get("meter", "odometer")
    if meter not in forms.METERS:
        meter = "odometer"
    as_of, filter_error = None, None
    try:
        as_of = forms.instant(request.GET, "as_of")
    except CommandRefused:
        status, filter_error = 400, "Enter the date and time to look back to."
    number = request.GET.get("page", "1")
    number = int(number) if number.isascii() and number.isdigit() and len(number) < 7 else 1
    offset = (max(number, 1) - 1) * PAGE_SIZE
    rows, total = readings_history(
        str(user.organization_id),
        str(subject.pk),
        kind=meter,
        as_of=as_of,
        offset=offset,
        limit=PAGE_SIZE,
    )
    latest = _latest(str(user.organization_id), VEHICLE_SCOPE, [str(subject.pk)])[str(subject.pk)]
    form = forms.posted_values(request.POST)
    if not form["odometer_unit"]:
        form["odometer_unit"] = latest.get("odometer", {}).get("unit", "mi")
    context = {
        "title": f"Readings of {subject.display_name}",
        "vehicle": subject,
        "meter": meter,
        "meters": tuple(forms.METERS.items()),
        "as_of": as_of,
        "as_of_value": request.GET.get("as_of", ""),
        "filter_error": filter_error,
        "rows": [_reading_row(row) for row in rows],
        "total": total,
        "number": number,
        "previous": number - 1 if number > 1 else None,
        "next": number + 1 if offset + PAGE_SIZE < total else None,
        "latest": latest,
        "form": form,
        "distance_units": tuple(rule_forms.DISTANCE_LABELS.items()),
        "confirmations": forms.confirmations(request.POST, wrong, "taken_at") if posted else (),
        "error": error,
        "error_field": getattr(wrong, "field", None),
        "operation_id": admin_pages.new_operation_id(),
    }
    return _page(
        request,
        "readings",
        VEHICLE_SCOPE.module,
        groups,
        context,
        status=status,
        current="vehicles",
    )


@never_cache
@METHODS
def reading(request, vehicle_id, meter, reading_id):
    """One reading: its values, and correcting, replacing or invalidating it (ODO-5, MTR-3)."""
    invalidating = request.method == "POST" and request.POST.get("do") == "invalidate"
    if invalidating:
        # An Administrator needs only to see the module; the command checks the role itself.
        user, groups, refused = _open(request, VEHICLE_SCOPE.module)
    else:
        user, groups, refused = _enter(request, VEHICLE_SCOPE)
    if refused:
        return refused
    subject = _subject(user, VEHICLE_SCOPE, vehicle_id)
    if meter not in forms.METERS:
        raise Http404
    failed = None
    if request.method == "POST":
        try:
            body, failed = _change_reading(request, user, str(subject.pk), meter, str(reading_id))
        except CommandDenied:
            return _forbidden(request)
        if body:
            return _back(
                VEHICLE_SCOPE,
                "reading",
                vehicle_id,
                meter,
                body["entries"][meter] if request.POST.get("do") == "replace" else reading_id,
            )
    status, error, wrong = failed or NO_FAILURE
    rows, _total = readings_history(
        str(user.organization_id), str(subject.pk), kind=meter, root_id=str(reading_id)
    )
    if not rows:
        raise Http404
    row = rows[0]
    own = str(row.values[0].actor.pk) == str(user.pk)
    changeable = row.source == "MAINTENANCE" and row.status == "EFFECTIVE"
    action = request.POST.get("do", "") if failed else ""
    form = {
        "odometer": rule_forms.plain(row.current.value),
        "hours": rule_forms.plain(row.current.value),
        "taken_at": forms.local_input(row.taken_at),
        "reason": "",
    }
    if failed:
        form = forms.posted_values(request.POST)
    context = {
        "title": f"{forms.METERS[meter]} reading",
        "vehicle": subject,
        "meter": meter,
        "reading": _reading_row(row),
        "can_change": changeable and own and RECORD in groups,
        "can_invalidate": changeable
        and not own
        and Role.ADMINISTRATOR in navigation.roles_for(user),
        "action": action,
        "value": form[meter],
        "stored_value": rule_forms.plain(row.current.value),
        "stored_taken_at": forms.local_input(row.taken_at),
        "form": form,
        "confirmations": forms.confirmations(request.POST, wrong, "taken_at") if failed else (),
        "error": error,
        "error_field": getattr(wrong, "field", None),
        "operation_ids": {
            name: admin_pages.new_operation_id() for name in ("correct", "replace", "invalidate")
        },
    }
    return _page(
        request, "reading", VEHICLE_SCOPE.module, groups, context, status=status, current="vehicles"
    )


def _change_reading(request, user, vehicle_id, meter, reading_id):
    action, reason = request.POST.get("do", ""), request.POST.get("reason", "")
    known = {"vehicle_id": vehicle_id, "reason": reason, "refused": forms.refusal}
    try:
        if action == "invalidate":
            command = reading_commands.invalidate_reading
            values = {"kind": meter, "reading_id": reading_id}
        elif action == "correct":
            command = reading_commands.correct_reading
            values = {
                "kind": meter,
                "reading_id": reading_id,
                "expected_tip_id": request.POST.get("tip", ""),
                "value": forms.amount(request.POST, meter),
                "confirm": meter in forms.confirmed(request.POST, "taken_at"),
            }
        elif action == "replace":
            command = reading_commands.replace_readings
            values = {
                "replacing": {meter: reading_id},
                "readings": forms.read_readings(request.POST, (meter,)),
                "taken_at": forms.instant(request.POST, "taken_at"),
                "confirm": forms.confirmed(request.POST, "taken_at"),
            }
        else:
            return None, forms.refusal(commands.WorkRefused("INVALID_REQUEST"))
        return _save(request, user, command, **known, **values)
    except CommandRefused as wrong:
        return None, forms.refusal(wrong)
    except ValueError:  # a changed hidden field
        return None, forms.refusal(commands.WorkRefused("INVALID_REQUEST"))
