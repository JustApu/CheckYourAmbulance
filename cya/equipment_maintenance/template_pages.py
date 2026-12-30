"""Setup pages for starting checklists from a template or a copy (SPEC §11.12 EQC-6, EQC-16)."""

import uuid
from decimal import Decimal

from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.core import admin_pages
from cya.core.audit_commands import CommandRefused
from cya.equipment_maintenance import check_templates, checklist_copies
from cya.equipment_maintenance import schedule_pages as schedule_forms
from cya.equipment_maintenance.checklist_pages import (
    REFUSALS as CHECKLIST_REFUSALS,
)
from cya.equipment_maintenance.checklist_pages import (
    _asset,
    _display_item,
    _posted_display_rows,
    _posted_items,
    _user,
    refused_text,
    sees_module,
)
from cya.equipment_maintenance.models import (
    FIRST_DATES,
    MAX_ITEM_NAME,
    EquipmentChecklistDraft,
    EquipmentChecklistOpen,
)
from cya.equipment_maintenance.schedule_values import (
    NO_FIRST_DATE,
    as_row,
    schedule_from_json,
    schedule_of,
)
from cya.equipment_maintenance.schedule_words import schedule_text
from cya.maintenance import assets
from cya.maintenance.check_gate import equipment_checks_page
from cya.maintenance.rule_pages import module_nav
from cya.routing.modules import EQUIPMENT_MAINTENANCE

LIST = "equipment-maintenance-checklist-templates"
TEMPLATE = "equipment-maintenance-checklist-template"
RELOAD = "Reload the page before trying again."
BLANK_ROWS = 3
SCHEDULE_FIELDS = frozenset(
    {*schedule_forms.SET_FIELDS, "weekdays"} - {"first_date", "effective_at"}
)
TEMPLATE_FIELDS = frozenset({"stage", "revision", "name", *SCHEDULE_FIELDS})
WHY_LEFT_OUT = {
    check_templates.RETIRED: "it is retired or written off",
    check_templates.CHECKLIST: "it already has a checklist; edit that one",
    check_templates.DRAFT: "it already has a draft of a checklist; edit or discard that one",
}
# code: (status, message, field, whether to load the page again)
REFUSALS = {
    "INVALID_TEMPLATE_NAME": (
        400,
        f"Enter a name of at most {MAX_ITEM_NAME} characters.",
        "name",
        False,
    ),
    "TEMPLATE_NEEDS_ITEMS": (400, "A template needs at least one item.", "items", False),
    "INVALID_TEMPLATE_REFERENCE": (400, f"The form was not valid. {RELOAD}", None, True),
    "TEMPLATE_NOT_FOUND": (400, "That template was not found.", None, True),
    "STALE_CHECK_TEMPLATE": (409, f"Someone else changed this template. {RELOAD}", None, True),
    "CHECK_TEMPLATE_NOT_IN_USE": (
        409,
        "This template is out of use, so it cannot be applied.",
        None,
        True,
    ),
    "NO_CHANGE": (409, "Nothing was different, so nothing was saved.", None, False),
    "TEMPLATE_ASSET_COUNT": (
        400,
        f"Choose from 1 to {check_templates.MAX_ASSETS} assets.",
        "assets",
        False,
    ),
    "TEMPLATE_ASSETS_CHANGED": (
        409,
        "One of the assets changed after the preview: it got a checklist or a draft, lost one, or "
        "was retired or restored. Check the choice below and preview again.",
        "assets",
        False,
    ),
    "COPY_SOURCE_CHANGED": (
        409,
        "The other asset's checklist or schedule changed after this page was opened.",
        None,
        True,
    ),
    "INVALID_CHECKLIST_ITEMS": (400, CHECKLIST_REFUSALS["INVALID_CHECKLIST_ITEMS"], "items", False),
    **{
        code: (400, CHECKLIST_REFUSALS[code], None, True)
        for code in ("ASSET_NOT_FOUND", "ASSET_RETIRED", "INVALID_CHECKLIST_REFERENCE")
    },
    "CHECKLIST_EXISTS": (409, CHECKLIST_REFUSALS["CHECKLIST_EXISTS"], None, True),
}
NOT_THIS_FORM = REFUSALS["INVALID_TEMPLATE_REFERENCE"]
OVERLAP = (
    "Counted from this first date, the time after one check would reach the time before the next "
    "one. Choose another first date, or change the schedule first."
)
NOTICES = {
    "saved": "Template saved.",
    "applied": "Each of the chosen assets now has its own checklist from this template.",
}


def _refused(refusal):
    """What the page shows for a refusal of these commands, or of a schedule in them."""
    if refusal.reason_code == "INVALID_CHECKLIST_ITEM":
        return 400, refused_text(refusal), "items", False
    return REFUSALS.get(refusal.reason_code) or schedule_forms._failed(refusal)


def _refused_date(refusal):
    """The same where only the first date is chosen, so an overlap is placed there."""
    if refusal.reason_code == "SCHEDULE_OVERLAP":
        return 400, OVERLAP, "first_date", False
    return _refused(refusal)


def _unreadable(error):
    return 400, schedule_forms.FIELD_MESSAGES[error.field], error.field, False


def _run(request, command, *, refused=_refused, **values):
    return schedule_forms._run(request, command, refused=refused, **values)


def _render(request, name, access, context, *, failed=None, current="checklist-templates"):
    status, error, field, stale = failed or (200, None, None, False)
    context = {
        "error": error,
        "error_field": field,
        "reload_required": stale,
        "operation_id": admin_pages.new_operation_id(),
        "cya_module_nav": module_nav(EQUIPMENT_MAINTENANCE, access.groups, current),
        **context,
    }
    return render(request, f"equipment_maintenance/{name}.html", context, status=status)


def _number(value):
    return format(Decimal(value).normalize(), "f")


def item_words(item):
    """{name, what is recorded, instructions} of an item as a draft or a template keeps it."""
    kind = item["kind"]
    if kind == "count":
        what = f"Count, {item['expected_count']} {item['count_unit']} expected"
    elif kind == "measurement":
        low, high = item["measurement_min"], item["measurement_max"]
        what = f"Measurement in {item['measurement_unit']}"
        if low is not None:
            what += f", at least {_number(low)}"
        if high is not None:
            what += f"{', ' if low is None else ' and '}at most {_number(high)}"
    else:
        what = {"condition": "Passed or Failed", "expiration_date": "Expiration date"}[kind]
    return {"name": item["name"], "what": what, "instructions": item["instructions"]}


def _schedule_words(template):
    if template.schedule is None:
        return None
    return schedule_text(as_row(schedule_from_json(template.schedule)), first_date=False)


def _whole(value):
    return int(value) if value.isascii() and value.isdigit() and len(value) < 10 else None


# Templates


@never_cache
@equipment_checks_page
@require_http_methods(["GET", "HEAD"])
def template_list(request):
    found, response = _user(request)
    if response:
        return response
    user, access = found
    rows = [
        {
            "template": row,
            "items": len(row.items),
            "schedule": _schedule_words(row),
            "url": reverse(TEMPLATE, args=[row.template_key]),
            "apply_url": reverse(f"{TEMPLATE}-apply", args=[row.template_key]),
        }
        for row in check_templates.templates(str(user.organization_id))
    ]
    notice = NOTICES.get(request.GET.get("result"))
    context = {"title": "Checklist templates", "templates": rows, "notice": notice}
    return _render(request, "checklist_templates", access, context)


def _rows(items, blank=BLANK_ROWS):
    """The form's rows. A template's item has no identity; the row's own name removes it."""
    rows = [_display_item(item, i) for i, item in enumerate(items, start=1)]
    for position, row in enumerate(rows, start=1):
        row["draft_item_id"] = row["draft_item_id"] or f"row-{position}"
    return _with_blank(rows, blank)


def _with_blank(rows, blank=BLANK_ROWS):
    return rows + [
        _display_item({"kind": "condition"}, len(rows) + number) for number in range(1, blank + 1)
    ]


def _schedule_form(template):
    if template is None or template.schedule is None:
        return {"repeat": "", "window_unit": "hours", "grace_unit": "hours", "weekdays": ()}
    return schedule_forms._form_of(as_row(schedule_from_json(template.schedule)))


def _posted_schedule(post, prior):
    """The template's schedule from the form, or None for no schedule."""
    if post.get("repeat", "").strip():
        values = schedule_forms.posted_repetition(post, NO_FIRST_DATE)
        del values["first_date"]
        return values
    typed = ("every", "due_time", "window_amount", "grace_amount", "weekdays")
    if (prior is None or prior.schedule is None) and any(post.get(name) for name in typed):
        raise schedule_forms._Unreadable("repeat")
    return None


def _template_page(request, access, template=None, *, failed=None, sent=False, more=False):
    """The form of a new template, or of one with its history.

    ``sent`` shows what was sent instead, with its own revision, and ``more`` adds empty rows to it.
    """
    post = request.POST
    history = []
    if template:
        history = [
            {
                "revision": row.revision,
                "name": row.name,
                "active": row.active,
                "items": [item_words(item) for item in row.items],
                "schedule": _schedule_words(row),
                "recorded_at": row.recorded_at,
                "who": row.actor_user.display_name or row.actor_user.email,
            }
            for row in check_templates.template_revisions(
                template.organization_id, template.template_key
            )
            .select_related("actor_user")
            .order_by("-revision")
        ]
    if sent:
        form = {name: post.get(name, "") for name in SCHEDULE_FIELDS}
        form["weekdays"] = tuple(post.getlist("weekdays"))
        rows = _with_blank(_posted_display_rows(request), BLANK_ROWS if more else 0)
        rows = rows or _with_blank([])
    else:
        form = _schedule_form(template)
        rows = _rows(template.items if template else [])
    context = {
        "title": template.name if template else "Add a checklist template",
        "template": template,
        "name": post.get("name", "") if sent else (template.name if template else ""),
        "items": rows,
        "form": form,
        "revision": post.get("revision", "") if sent else (template.revision if template else 0),
        "repeats": (("", "No schedule"), *schedule_forms.REPEATS),
        "units": schedule_forms.UNITS,
        "day_names": [(str(i), name) for i, name in enumerate(schedule_forms.DAY_NAMES)],
        "active_operation_id": admin_pages.new_operation_id(),
        "history": history,
        "notice": NOTICES.get(request.GET.get("result")) if request.method == "GET" else None,
    }
    return _render(request, "checklist_template", access, context, failed=failed)


def _save(request, prior):
    """The refusal of the posted template, or None after it was saved."""
    post = request.POST
    if _whole(post.get("revision", "")) is None:
        return NOT_THIS_FORM
    try:
        items = _posted_items(request, TEMPLATE_FIELDS)
    except (TypeError, ValueError) as error:
        return 400, str(error)[:1].upper() + str(error)[1:], "items", False
    for item in items:
        item.pop("draft_item_id", None)
    try:
        schedule = _posted_schedule(post, prior)
    except schedule_forms._Unreadable as error:
        return _unreadable(error)
    except CommandRefused as refusal:
        return _refused(refusal)
    named = {}
    if prior:
        named = {
            "template_id": str(prior.template_key),
            "expected_revision": _whole(post["revision"]),
        }
    return _run(
        request,
        check_templates.save_template,
        name=post.get("name", ""),
        items=items,
        schedule=schedule,
        **named,
    )


@never_cache
@equipment_checks_page
@require_http_methods(["GET", "HEAD", "POST"])
def template_new(request):
    found, response = _user(request)
    if response:
        return response
    _person, access = found
    if request.method != "POST":
        return _template_page(request, access)
    if request.POST.get("stage") == "more":
        return _template_page(request, access, sent=True, more=True)
    failed = _save(request, None)
    if failed:
        return _template_page(request, access, failed=failed, sent=True)
    return HttpResponseRedirect(f"{reverse(LIST)}?result=saved")


def _template_or_404(user, template_id):
    latest = check_templates.template_revisions(str(user.organization_id), str(template_id)).last()
    if latest is None:
        raise Http404
    return latest


def _to_template(template, result):
    url = reverse(TEMPLATE, args=[template.template_key])
    return HttpResponseRedirect(f"{url}?result={result}")


@never_cache
@equipment_checks_page
@require_http_methods(["GET", "HEAD", "POST"])
def template(request, template_id):
    """One template: change it, take it out of use and back, and its history."""
    found, response = _user(request)
    if response:
        return response
    user, access = found
    row = _template_or_404(user, template_id)
    if request.method != "POST":
        return _template_page(request, access, row)
    stage = request.POST.get("stage")
    if stage == "more":
        return _template_page(request, access, row, sent=True, more=True)
    if stage == "active":
        revision, active = _whole(request.POST.get("revision", "")), request.POST.get("active")
        failed = NOT_THIS_FORM
        if revision is not None and active in ("0", "1"):
            failed = _run(
                request,
                check_templates.set_template_active,
                template_id=str(template_id),
                expected_revision=revision,
                active=active == "1",
            )
    else:
        failed = _save(request, row)
    if failed:
        return _template_page(request, access, row, failed=failed, sent=stage != "active")
    return _to_template(row, "saved")


# Applying


def _ids(values):
    """These asset ids in canonical form, each once, or None."""
    try:
        ids = [str(uuid.UUID(value)) for value in values]
    except ValueError:
        return None
    return ids if ids == list(values) and len(set(ids)) == len(ids) else None


def _skipped(post):
    """{asset id: why} of the assets that the preview left out."""
    return dict(value.partition(":")[::2] for value in post.getlist("skipped"))


def _choose_page(request, access, template, *, failed=None):
    """Choose the assets, and the first date of a schedule. After a refusal with what was sent."""
    organization_id = str(template.organization_id)
    fleet = assets.asset_subjects(organization_id, active_only=True)
    # An asset that was chosen and is retired by now is named too, with the reason (EQC-6).
    sent = [*request.POST.getlist("asset"), *_skipped(request.POST)]
    active = {subject.pk for subject in fleet}
    fleet += [
        subject
        for subject in assets.asset_subjects(organization_id, _ids(sent) or ())
        if subject.pk not in active
    ]
    why = check_templates.left_out(organization_id, fleet)
    context = {
        "title": f"Apply {template.name}",
        "template": template,
        "schedule": _schedule_words(template),
        "fleet": [subject for subject in fleet if subject.pk not in why],
        "left_out": [
            {"name": subject.display_name, "why": WHY_LEFT_OUT[why[subject.pk]]}
            for subject in fleet
            if subject.pk in why
        ],
        "chosen": request.POST.getlist("asset"),
        "first_date": request.POST.get("first_date", ""),
        "first_dates": [day.isoformat() for day in FIRST_DATES],
        "limit": check_templates.MAX_ASSETS,
    }
    return _render(request, "checklist_template_choose", access, context, failed=failed)


def _first_date(request, template):
    """The chosen first date, checked with the schedule; None for a template without one."""
    if template.schedule is None:
        return None
    first_date = schedule_forms.posted_first_date(request.POST)
    check_templates.schedule_for(template, first_date)
    return first_date


@never_cache
@equipment_checks_page
@require_http_methods(["GET", "HEAD", "POST"])
def template_apply(request, template_id):
    """Choose assets, see what each will get, then start all of their checklists, or none."""
    found, response = _user(request)
    if response:
        return response
    user, access = found
    row = _template_or_404(user, template_id)
    if not row.active:
        failed = REFUSALS["CHECK_TEMPLATE_NOT_IN_USE"]
        return _template_page(request, access, row, failed=failed)
    if request.method != "POST":
        return _choose_page(request, access, row)

    post = request.POST
    stage, chosen = post.get("stage"), _ids(post.getlist("asset"))
    allowed = {"csrfmiddlewaretoken", "stage", "asset", "first_date"}
    if stage == "apply":
        allowed |= {"operation_id", "revision", "skipped"}
    if stage not in ("preview", "apply") or set(post) - allowed or chosen is None:
        return _choose_page(request, access, row, failed=NOT_THIS_FORM)
    try:
        first_date = _first_date(request, row)
    except schedule_forms._Unreadable as error:
        return _choose_page(request, access, row, failed=_unreadable(error))
    except CommandRefused as refusal:
        return _choose_page(request, access, row, failed=_refused_date(refusal))

    if stage == "apply":
        failed = _run(
            request,
            check_templates.apply_template,
            refused=_refused_date,
            template_id=str(template_id),
            expected_revision=_whole(post.get("revision", "")),
            asset_ids=chosen,
            skipped=_skipped(post),
            first_date=first_date,
        )
        if failed:
            return _choose_page(request, access, row, failed=failed)
        return _to_template(row, "applied")

    if not 1 <= len(chosen) <= check_templates.MAX_ASSETS:
        return _choose_page(request, access, row, failed=REFUSALS["TEMPLATE_ASSET_COUNT"])
    organization_id = str(user.organization_id)
    subjects = assets.asset_subjects(organization_id, chosen)
    if len(subjects) != len(chosen):
        return _choose_page(request, access, row, failed=REFUSALS["ASSET_NOT_FOUND"])
    why = check_templates.left_out(organization_id, subjects)
    schedule = check_templates.schedule_for(row, first_date)
    context = {
        "title": f"Apply {row.name}",
        "template": row,
        "start": [subject for subject in subjects if subject.pk not in why],
        "skipped": [
            {
                "name": subject.display_name,
                "why": WHY_LEFT_OUT[why[subject.pk]],
                "value": f"{subject.pk}:{why[subject.pk]}",
            }
            for subject in subjects
            if subject.pk in why
        ],
        "items": [item_words(item) for item in row.items],
        "schedule": schedule_text(as_row(schedule)) if schedule else None,
        "first_date": first_date.isoformat() if first_date else None,
    }
    return _render(request, "checklist_template_apply", access, context)


# A copy


def _copy_page(request, access, asset_id, record, *, failed=None):
    organization_id = str(request.cya_user.organization_id)
    named = {"organization_id": organization_id, "asset_id": asset_id}
    taken = any(
        model.objects.filter(**named).exists()
        for model in (EquipmentChecklistOpen, EquipmentChecklistDraft)
    )
    opened = EquipmentChecklistOpen.objects.filter(organization_id=organization_id)
    sources = assets.asset_subjects(organization_id, opened.values_list("asset_id", flat=True))
    chosen = (request.POST if failed else request.GET).get("source", "")
    source = next((subject for subject in sources if subject.pk == chosen), None)
    shown = None
    if source and not taken:
        now = timezone.now()
        _checklist, version, items, row = checklist_copies.source_of(organization_id, chosen, now)
        shown = {
            "id": source.pk,
            "name": source.display_name,
            "active": source.active,
            "revision": version.revision,
            "takes_effect": version.effective_at if version.effective_at > now else None,
            "items": [item_words(item) for item in items],
            "schedule": row and schedule_text(as_row(schedule_of(row))),
            # A refused form keeps its own references: a newer checklist has to be looked at first.
            "version_id": request.POST.get("source_version_id", "") if failed else version.pk,
            "schedule_id": (
                request.POST.get("schedule_id", "") if failed else (row.pk if row else "")
            ),
        }
    context = {
        "title": f"Copy a checklist · {record.name}",
        "record": record,
        "asset_id": asset_id,
        "may_start": record.active and not taken,
        "taken": taken,
        "sources": [
            {"id": subject.pk, "name": subject.display_name, "active": subject.active}
            for subject in sources
        ],
        "chosen": chosen,
        "source": shown,
        "unknown_source": bool(chosen) and source is None,
        "keep_schedule": request.POST.get("keep_schedule") == "1",
        "first_date": request.POST.get("first_date", ""),
        "first_dates": [day.isoformat() for day in FIRST_DATES],
        "sees_module": sees_module(access),
    }
    return _render(request, "checklist_copy", access, context, failed=failed, current="assets")


@never_cache
@equipment_checks_page
@require_http_methods(["GET", "HEAD", "POST"])
def checklist_copy(request, asset_id):
    """Choose an asset, see its checklist, and start this asset's draft from it."""
    found, response = _user(request)
    if response:
        return response
    _person, access = found
    asset_id, record = _asset(request, asset_id)
    if request.method != "POST":
        return _copy_page(request, access, asset_id, record)
    post = request.POST
    allowed = {"csrfmiddlewaretoken", "operation_id", "source", "source_version_id", "schedule_id"}
    failed, first_date, keep = None, None, post.get("keep_schedule") == "1"
    if set(post) - allowed - {"keep_schedule", "first_date"}:
        failed = NOT_THIS_FORM
    elif keep:
        try:
            first_date = schedule_forms.posted_first_date(post)
        except schedule_forms._Unreadable as error:
            failed = _unreadable(error)
    elif post.get("first_date"):
        failed = 400, "Tick to keep the schedule, or clear its first date.", "first_date", False
    failed = failed or _run(
        request,
        checklist_copies.copy_checklist,
        refused=_refused_date,
        asset_id=asset_id,
        source_asset_id=post.get("source", ""),
        source_version_id=post.get("source_version_id", ""),
        schedule_id=(post.get("schedule_id") or "missing") if keep else None,
        first_date=first_date,
    )
    if failed:
        return _copy_page(request, access, asset_id, record, failed=failed)
    url = reverse("equipment-checklist", args=[asset_id])
    return HttpResponseRedirect(f"{url}?result=copied")
