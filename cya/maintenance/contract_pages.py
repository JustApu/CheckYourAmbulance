"""The module-specific contract pages and history (SPEC MCO-1 to MCO-6, issue #813)."""

from datetime import datetime, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from django.http import Http404, HttpResponseRedirect
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from cya.core import admin_pages as django_admin_pages
from cya.core.audit_commands import CommandDenied
from cya.maintenance import contract_forms, contracts
from cya.maintenance.access import user_groups
from cya.maintenance.costs import GROUP as COSTS_GROUP
from cya.maintenance.rule_pages import (
    MODULE_LABELS,
    _forbidden,
    _open,
    _page,
    _revision,
    _save,
    _url,
)
from cya.maintenance.subjects import ASSET_SCOPE, VEHICLE_SCOPE, scope_for_module
from cya.maintenance.vendors import service_vendors, vendor_names
from cya.routing.modules import module_is_subscribed

STATE_LABELS = {
    "not_started": "Not started",
    "active": "Active",
    "expiring": "Expiring",
    "expired": "Expired",
    "ended": "Ended",
}
KIND_LABELS = {"WARRANTY": "Warranty", "SERVICE": "Service contract"}
CONTRACT_GROUP = "contracts"
SCOPES = {"vehicle": VEHICLE_SCOPE, "asset": ASSET_SCOPE}


def _parse_at(value):
    if not value:
        return None
    if len(value) > 64:
        raise Http404
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        raise Http404 from None
    if not timezone.is_aware(found):
        raise Http404
    return found


def _state(view):
    return STATE_LABELS.get(view.state.name, "Unknown")


def _station_today(user):
    return timezone.now().astimezone(ZoneInfo(user.organization.station_zone)).date()


def _renewal_values(request, failed_action, renewal_start):
    if failed_action != "renew":
        return {"start_on": renewal_start, "end_on": "", "cost": ""}
    return {
        "start_on": request.POST.get("start_on", renewal_start),
        "end_on": request.POST.get("end_on", ""),
        "cost": request.POST.get("cost", ""),
    }


def _contract_row(view, scope):
    section = view.sections.get(scope.kind)
    subjects = tuple(
        subject
        for subject in (section.subjects if section else ())
        if subject.removed_on is None
    )
    return {
        "id": view.id,
        "kind": KIND_LABELS.get(view.kind, "Contract"),
        "name": view.name,
        "vendor": view.vendor_name,
        "number": view.number,
        "state": _state(view),
        "until": view.state.until,
        "subjects": subjects,
        "withheld": bool(view.withheld),
        "url": _url(scope.module, "contract", view.id),
    }


def _list_values(request):
    search = request.GET.get("search", "")
    state = request.GET.get("state", "")
    subject_id = request.GET.get("subject", "")
    vendor_id = request.GET.get("vendor", "")
    ended = request.GET.get("ended", "")
    if len(search) > 100 or state not in {"", *STATE_LABELS} or ended not in {"", "1"}:
        raise Http404
    return search, state, subject_id, vendor_id, ended == "1" or state == "ended"


def _creation_scopes(user, current_scope):
    available = []
    for scope in SCOPES.values():
        if module_is_subscribed(scope.module) and "contracts" in user_groups(user, scope.module):
            available.append(scope)
    if current_scope not in available:
        raise Http404
    return available


def _create_context(user, module, scope, cover_scopes, failed=None):
    form = failed[1] if failed else {}
    options = []
    for one in cover_scopes:
        field = f"{one.kind}_id"
        coverage_field = f"{one.kind}_coverage"
        options.append(
            {
                "kind": one.kind,
                "label": "Vehicles" if one.kind == "vehicle" else "Equipment assets",
                "field": field,
                "coverage_field": coverage_field,
                "selected_ids": form.get(field, ()),
                "coverage": form.get(coverage_field, ""),
                "subjects": [
                    {"id": str(subject.pk), "name": subject.display_name}
                    for subject in one.subjects(str(user.organization_id))
                ],
            }
        )
    return {
        "title": "Add a contract",
        "contracts_url": _url(module, "contracts"),
        "vendors": service_vendors(str(user.organization_id)),
        "kind_choices": contract_forms.KINDS,
        "cover_options": options,
        "costs_allowed": (bool(failed[4]) if failed else COSTS_GROUP in user_groups(user, module)),
        "form": form,
        "error": failed[2] if failed else "",
        "error_field": failed[3] if failed else None,
        "operation_id": django_admin_pages.new_operation_id(),
        "current": "contracts",
    }


def _create_refusal(refused):
    field = getattr(refused, "field", None)
    words = {
        "INVALID_CONTRACT": {
            "kind": "Choose a contract kind.",
            "name": "Enter a contract name.",
            "vendor": "Choose a service vendor.",
            "number": "Check the contract number.",
            "start_on": "Enter a valid start date.",
            "end_on": "Enter an end date on or after the start date.",
            "subjects": "Choose at least one vehicle or asset.",
            "vehicle": "Check the vehicle selection.",
            "asset": "Check the asset selection.",
        },
        "INVALID_COST": {"cost": "Enter a non-negative cost with at most four decimal places."},
        "TERM_ENDS_FIRST": {"end_on": "The end date must be on or after the start date."},
        "TERMS_OVERLAP": {"start_on": "Terms may not overlap. Check their dates."},
        "NO_SUBJECT": {"subjects": "Choose at least one active vehicle or asset."},
        "SUBJECT_INACTIVE": {"subjects": "Only active vehicles or assets can be added."},
        "VENDOR_NOT_FOUND": {"vendor": "Choose a service vendor from this agency."},
        "VENDOR_INACTIVE": {"vendor": "Choose an active service vendor."},
    }
    field_words = words.get(refused.reason_code, {})
    fallback = {
        "INVALID_CONTRACT": "Check the contract form and try again.",
        "STALE_CONTRACT": "Someone changed this contract. Reload it before trying again.",
    }.get(refused.reason_code, "Check the form and try again.")
    return (
        409 if refused.reason_code in {"TERMS_OVERLAP", "STALE_CONTRACT"} else 400,
        field_words.get(field) or field_words.get("subjects") or fallback,
        field,
    )


@never_cache
@require_http_methods(["GET", "POST"])
def contract_new(request, module):
    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, CONTRACT_GROUP)
    if refused:
        return refused
    cover_scopes = _creation_scopes(user, scope)
    form = {
        "kind": "WARRANTY",
        "name": "",
        "number": "",
        "vendor": "",
        "start_on": _station_today(user).isoformat(),
        "end_on": "",
        "cost": "",
        "vehicle_coverage": "",
        "asset_coverage": "",
        "vehicle_id": [],
        "asset_id": [],
    }
    failed = None
    if request.method == "POST":
        for key in form:
            form[key] = (
                request.POST.getlist(key) if key.endswith("_id") else request.POST.get(key, "")
            )
        selected = [one for one in cover_scopes if request.POST.getlist(f"{one.kind}_id")]
        costs_allowed = bool(selected) and all(
            COSTS_GROUP in user_groups(user, one.module) for one in selected
        )
        try:
            text, terms, cover = contract_forms.create_values(
                request.POST,
                cover_kinds={one.kind for one in cover_scopes},
                costs_allowed=costs_allowed,
            )
            body, refused = _save(
                request,
                user,
                contracts.create_contract,
                refused=_create_refusal,
                scope=scope,
                text=text,
                terms=terms,
                cover=cover,
            )
            if body is not None:
                return HttpResponseRedirect(
                    f"{_url(module, 'contract', body['contract_id'])}?saved=1"
                )
            status, message, refusal = refused
            failed = (status, form, message, getattr(refusal, "field", None), costs_allowed)
        except CommandDenied:
            return _forbidden(request)
        except contracts.ContractRefused as refusal:
            status, message, field = _create_refusal(refusal)
            failed = (status, form, message, field, costs_allowed)
        except (ValueError, TypeError):
            failed = (400, form, "Check the form and try again.", "form", costs_allowed)
    return _page(
        request,
        "contract_form",
        module,
        groups,
        _create_context(user, module, scope, cover_scopes, failed),
        status=(failed[0] if failed else 200),
        current="contracts",
    )


@never_cache
@require_GET
def contract_list(request, module):
    from cya.maintenance import contracts

    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, CONTRACT_GROUP)
    if refused:
        return refused
    search, state, subject_id, vendor_id, ended = _list_values(request)
    views = contracts.contract_list(
        user,
        scope,
        search=search,
        state=state,
        subject_id=subject_id,
        vendor_id=vendor_id,
        ended=ended,
    )
    rows = [_contract_row(view, scope) for view in views]
    subjects = scope.subjects(str(user.organization_id))
    subject_choices = [
        {
            "id": str(subject.pk),
            "name": subject.display_name,
            "selected": str(subject.pk) == subject_id,
        }
        for subject in subjects
    ]
    vendor_choices = [
        {"id": row["id"], "name": row["name"], "selected": row["id"] == vendor_id}
        for row in service_vendors(str(user.organization_id))
    ]
    return _page(
        request,
        "contracts",
        module,
        groups,
        {
            "title": f"{MODULE_LABELS[module]} contracts",
            "contracts_url": _url(module, "contracts"),
            "new_contract_url": _url(module, "contract-new"),
            "rows": rows,
            "search": search,
            "state": state,
            "subject_id": subject_id,
            "vendor_id": vendor_id,
            "ended": ended,
            "states": tuple((key, label) for key, label in STATE_LABELS.items()),
            "subjects": subject_choices,
            "vendors": vendor_choices,
            "subject_label": scope.kind.capitalize(),
            "subject_plural": "vehicles" if scope.kind == "vehicle" else "assets",
            "current": "contracts",
            "detail_label": "Open contract",
        },
        current="contracts",
    )


@never_cache
@require_GET
def contract_detail(request, module, contract_id):
    return _contract_detail(request, module, contract_id)


def _contract_detail(request, module, contract_id, failed=None, file_failed=None):
    from cya.maintenance import contracts
    from cya.maintenance.contract_file_pages import file_context

    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, CONTRACT_GROUP)
    if refused:
        return refused
    at = _parse_at(request.GET.get("at", ""))
    view = contracts.contract_view(user, scope, str(contract_id), at=at)
    if view is None:
        raise Http404
    sections = [
        (kind, section) for kind, section in view.sections.items() if kind in {"vehicle", "asset"}
    ]
    status = (failed or file_failed or (200, None, None))[0]
    error, refusal = failed[1:] if failed else (None, None)
    field_error = getattr(refusal, "field", None)
    files_context = file_context(request, user, module, view, at=at, failed=file_failed)
    failed_coverage_kind = (
        request.POST.get("subject_kind", "")
        if failed and request.method == "POST" and request.POST.get("do") == "coverage"
        else ""
    )
    coverage_editors = []
    for kind, section in sections:
        one_scope = SCOPES[kind]
        if kind not in view.can or not module_is_subscribed(one_scope.module):
            continue
        current_ids = {
            subject.id for subject in section.subjects if subject.removed_on is None
        }
        subject_rows = {
            str(row.pk): row
            for row in one_scope.subjects(str(user.organization_id), active_only=True)
        }
        subject_rows.update(
            {
                str(row.pk): row
                for row in one_scope.subjects(str(user.organization_id), current_ids)
                if str(row.pk) not in subject_rows
            }
        )
        posted_for_section = failed_coverage_kind == kind
        posted_subjects = set(request.POST.getlist("subjects")) if posted_for_section else set()
        field_error = getattr(failed[2], "field", None) if posted_for_section else None
        coverage_editors.append(
            {
                "kind": kind,
                "label": "Vehicles" if kind == "vehicle" else "Equipment assets",
                "subjects": [
                    {
                        "id": subject_id,
                        "name": row.display_name,
                        "active": row.active,
                        "selected": (
                            subject_id in posted_subjects
                            if posted_for_section
                            else subject_id in current_ids
                        ),
                        "current": subject_id in current_ids,
                    }
                    for subject_id, row in sorted(
                        subject_rows.items(), key=lambda item: item[1].display_name.casefold()
                    )
                ],
                "coverage": (
                    request.POST.get("coverage", "")
                    if posted_for_section
                    else section.coverage
                ),
                "revision": (
                    request.POST.get("text_revision", "")
                    if posted_for_section
                    else section.coverage_revision
                ),
                "baseline": (
                    request.POST.getlist("baseline_subjects")
                    if posted_for_section
                    else sorted(current_ids)
                ),
                "operation_id": django_admin_pages.new_operation_id(),
                "field_error": field_error,
                "error": bool(
                    posted_for_section
                    and field_error in {None, "subjects", kind, f"{kind}_coverage"}
                ),
                "subject_error": posted_for_section
                and field_error in {None, "subjects", kind},
                "coverage_error": posted_for_section
                and field_error in {None, f"{kind}_coverage"},
            }
        )
    vendor_rows = service_vendors(str(user.organization_id))
    if view.vendor_id not in {row["id"] for row in vendor_rows}:
        names = vendor_names(str(user.organization_id), [view.vendor_id])
        if view.vendor_id in names:
            vendor_rows = [
                *vendor_rows,
                {
                    "id": view.vendor_id,
                    "name": f"{names[view.vendor_id]} (no longer in use)",
                    "active": False,
                },
            ]
    today = _station_today(user)
    latest_end = max((term.end_on for term in view.terms if term.end_on), default=None)
    renewal_start = (latest_end + timedelta(days=1) if latest_end else today).isoformat()
    form_values = request.POST if failed and request.method == "POST" else None
    failed_action = request.POST.get("do", "") if failed and request.method == "POST" else ""
    failed_number = request.POST.get("number", "") if failed and request.method == "POST" else ""
    renewal_values = _renewal_values(request, failed_action, renewal_start)
    form_revision = (
        request.POST.get("expected_revision", "")
        if failed_action in {"basics", "end"}
        else view.revision
    )
    term_rows = [
        {
            "term": term,
            "operation_id": django_admin_pages.new_operation_id(),
            "start_value": (
                request.POST.get("start_on", "")
                if failed_action in {"term-save", "term-remove"}
                and failed_number == str(term.number)
                else term.start_on.isoformat()
            ),
            "end_value": (
                request.POST.get("end_on", "")
                if failed_action in {"term-save", "term-remove"}
                and failed_number == str(term.number)
                else term.end_on.isoformat()
                if term.end_on
                else ""
            ),
            "revision_value": (
                request.POST.get("revision", "")
                if failed_action in {"term-save", "term-remove"}
                and failed_number == str(term.number)
                else term.revision
            ),
            "cost_revision_value": (
                request.POST.get("cost_revision", "")
                if failed_action in {"term-save", "term-remove"}
                and failed_number == str(term.number)
                else term.cost_revision
            ),
            "cost_value": (
                request.POST.get("cost", "")
                if failed_action in {"term-save", "term-remove"}
                and failed_number == str(term.number)
                else str(term.cost)
                if term.cost is not None
                else ""
            ),
            "start_error": (
                failed_action in {"term-save", "term-remove"}
                and failed_number == str(term.number)
                and field_error in {"terms", "start_on"}
            ),
            "end_error": (
                failed_action in {"term-save", "term-remove"}
                and failed_number == str(term.number)
                and field_error in {"terms", "end_on"}
            ),
            "cost_error": (
                failed_action in {"term-save", "term-remove"}
                and failed_number == str(term.number)
                and field_error == "cost"
            ),
        }
        for term in view.terms
    ]
    return _page(
        request,
        "contract",
        module,
        groups,
        {
            "title": view.name,
            "contract": view,
            "kind_label": KIND_LABELS.get(view.kind, "Contract"),
            "state_label": _state(view),
            "kind_choices": contract_forms.KINDS,
            "sections": sections,
            "history_url": _url(module, "contract-history", contract_id),
            "contracts_url": _url(module, "contracts"),
            "current_url": _url(module, "contract", contract_id),
            "historical": at is not None,
            "at": at,
            "coverage_editors": coverage_editors,
            "form_revision": form_revision,
            "vendors": vendor_rows,
            "renewal_start": renewal_start,
            "renewal_values": renewal_values,
            "term_rows": term_rows,
            "change_url": _url(module, "contract-change", contract_id),
            "form_values": form_values,
            "failed_action": failed_action,
            "failed_term_number": failed_number,
            "can_edit_basics": at is None and "basics" in view.can,
            "can_edit_terms": at is None and "terms" in view.can,
            "can_edit_ended_costs": (
                at is None and "costs" in view.can and "terms" not in view.can
            ),
            "can_edit_coverage": bool(coverage_editors) and at is None,
            "can_end_contract": at is None and "end" in view.can,
            "change_operation_id": django_admin_pages.new_operation_id(),
            "renewal_operation_id": django_admin_pages.new_operation_id(),
            "coverage_operation_id": django_admin_pages.new_operation_id(),
            "end_operation_id": django_admin_pages.new_operation_id(),
            "error": error,
            "error_field": field_error,
            **files_context,
        },
        status=status,
        current="contracts",
    )


@never_cache
@require_http_methods(["POST"])
def contract_change(request, module, contract_id):
    scope = scope_for_module(module)
    user, _groups, refused = _open(request, module, CONTRACT_GROUP)
    if refused:
        return refused
    view = contracts.contract_view(user, scope, str(contract_id))
    if view is None:
        raise Http404
    action = request.POST.get("do", "")
    try:
        if action == "basics":
            command = contracts.change_contract
            values = {
                "expected_revision": _revision(request),
                "text": contract_forms.basic_values(request.POST),
            }
        elif action == "renew":
            command = contracts.save_terms
            values = {
                "terms": (
                    contract_forms.renewal_values(request.POST, costs_allowed="costs" in view.can),
                )
            }
        elif action in {"term-save", "term-remove"}:
            number_value = request.POST.get("number", "")
            revision_value = request.POST.get("revision", "")
            cost_revision_value = request.POST.get("cost_revision", "")
            if (
                not number_value.isascii()
                or not number_value.isdigit()
                or not 1 <= len(number_value) <= 6
            ):
                raise contracts.ContractRefused("INVALID_CONTRACT", "terms")
            if (
                not revision_value.isascii()
                or not revision_value.isdigit()
                or not cost_revision_value.isascii()
                or not cost_revision_value.isdigit()
            ):
                raise contracts.ContractRefused("INVALID_CONTRACT", "terms")
            number, revision, cost_revision = (
                int(number_value),
                int(revision_value),
                int(cost_revision_value),
            )
            term = next((one for one in view.terms if one.number == number), None)
            if term is None:
                raise contracts.ContractRefused("STALE_CONTRACT", "terms")
            command = contracts.save_terms
            values = {
                "terms": (
                    contract_forms.term_values(
                        request.POST,
                        costs_allowed=term.cost_shown,
                        number=number,
                        revision=revision,
                        cost_revision=cost_revision,
                        removed=action == "term-remove",
                    ),
                )
            }
        elif action == "coverage":
            kind = request.POST.get("subject_kind", "")
            section = view.sections.get(kind)
            if (
                kind not in SCOPES
                or section is None
                or kind not in view.can
                or not module_is_subscribed(SCOPES[kind].module)
            ):
                raise Http404
            baseline_ids = request.POST.getlist("baseline_subjects")
            text_revision = request.POST.get("text_revision", "")
            if not text_revision.isascii() or not text_revision.isdigit():
                raise contracts.ContractRefused("INVALID_CONTRACT", f"{kind}_coverage")
            command = contracts.save_cover
            values = {
                "cover": (
                    contract_forms.coverage_values(
                        request.POST,
                        kind=kind,
                        baseline_ids=baseline_ids,
                        text_revision=int(text_revision),
                    ),
                )
            }
        elif action == "end":
            command = contracts.end_contract
            values = {
                "expected_revision": _revision(request),
                "reason": request.POST.get("reason", ""),
            }
        else:
            raise contracts.ContractRefused("INVALID_CONTRACT", "form")
        body, failed = _save(
            request,
            user,
            command,
            refused=_change_refusal,
            scope=scope,
            contract_id=str(contract_id),
            **values,
        )
    except CommandDenied:
        return _forbidden(request)
    except contracts.ContractRefused as refusal:
        status, message, wrong = _change_refusal(refusal)
        return _contract_detail(request, module, contract_id, failed=(status, message, wrong))
    if body is not None:
        return HttpResponseRedirect(f"{_url(module, 'contract', contract_id)}?saved=1")
    return _contract_detail(request, module, contract_id, failed=failed)


def _change_refusal(refused):
    messages = {
        "INVALID_CONTRACT": {
            "kind": "Choose a contract kind.",
            "name": "Enter a contract name.",
            "vendor": "Choose a service vendor.",
            "number": "Check the contract number.",
            "start_on": "Enter a valid start date.",
            "end_on": "Enter an end date on or after the start date.",
            "terms": "Check the term dates.",
            "vehicle_coverage": "Check the vehicle coverage text.",
            "asset_coverage": "Check the equipment coverage text.",
            "form": "Choose a contract action and try again.",
        },
        "INVALID_COST": {"cost": "Enter a non-negative cost with at most four decimal places."},
        "TERMS_OVERLAP": {"terms": "Terms may not overlap. Adjust the dates and try again."},
        "STALE_CONTRACT": {
            "terms": "Someone changed this contract. Reload it before trying again.",
            "vehicle": "Someone changed vehicle coverage. Reload the contract and try again.",
            "asset": "Someone changed equipment coverage. Reload the contract and try again.",
            "vehicle_coverage": "Someone changed vehicle coverage. Reload the contract and try again.",
            "asset_coverage": "Someone changed equipment coverage. Reload the contract and try again.",
            "cost": "Someone changed this cost. Reload the contract and try again.",
            "none": "Someone changed this contract. Reload it before trying again.",
        },
        "CONTRACT_ENDED": {
            "terms": "This contract has ended and its terms cannot be changed.",
            "none": "This contract has ended and cannot be changed.",
        },
        "NO_TERM": {"terms": "A contract must keep at least one term."},
        "TERM_ENDS_FIRST": {"end_on": "The term end date must be on or after its start date."},
        "TOO_MANY_SUBJECTS": {"subjects": "This contract has reached its covered-subject limit."},
        "VEHICLE_NOT_FOUND": {"vehicle": "Choose a vehicle in this agency."},
        "ASSET_NOT_FOUND": {"asset": "Choose an asset in this agency."},
        "NO_SUBJECT": {"subjects": "A contract must cover at least one vehicle or asset."},
        "SUBJECT_INACTIVE": {
            "vehicle": "Only active vehicles can be added.",
            "asset": "Only active assets can be added.",
        },
        "VENDOR_NOT_FOUND": {"vendor": "Choose a service vendor from this agency."},
        "VENDOR_INACTIVE": {"vendor": "Choose an active service vendor."},
        "NO_CHANGE": {"form": "Nothing changed. Review the form and try again."},
    }
    fields = messages.get(refused.reason_code, {})
    fallback = {
        "INVALID_CONTRACT": "Check the contract form and try again.",
        "STALE_CONTRACT": "Someone changed this contract. Reload it before trying again.",
        "CONTRACT_ENDED": "This contract has ended and cannot be changed.",
    }.get(refused.reason_code, "Check the form and try again.")
    message = fields.get(refused.field) or fields.get("form") or fallback
    status = (
        409 if refused.reason_code in {"STALE_CONTRACT", "TERMS_OVERLAP", "CONTRACT_ENDED"} else 400
    )
    return status, message, refused


@never_cache
@require_GET
def contract_history(request, module, contract_id):
    from cya.maintenance import contracts

    scope = scope_for_module(module)
    user, groups, refused = _open(request, module, CONTRACT_GROUP)
    if refused:
        return refused
    current = contracts.contract_view(user, scope, str(contract_id))
    if current is None:
        raise Http404
    history = []
    for entry in contracts.contract_history(user, scope, str(contract_id)):
        view = contracts.contract_view(user, scope, str(contract_id), at=entry.at)
        if view is None:
            continue
        history.append(
            {
                "at": entry.at,
                "actor": entry.actor_name,
                "what": entry.what,
                "detail": entry.detail,
                "url": (
                    f"{_url(module, 'contract', contract_id)}?"
                    f"{urlencode({'at': entry.at.isoformat()})}"
                ),
                "kind_label": KIND_LABELS.get(view.kind, "Contract"),
                "name": view.name,
            }
        )
    return _page(
        request,
        "contract_history",
        module,
        groups,
        {
            "title": f"History · {current.name}",
            "contract": current,
            "history": history,
            "contracts_url": _url(module, "contracts"),
            "contract_url": _url(module, "contract", contract_id),
        },
        current="contracts",
    )
