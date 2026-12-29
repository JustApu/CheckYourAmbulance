"""The setup page for the schedule of an asset's checklist (SPEC §11.12 EQC-8, EQC-16)."""

import logging
import re
from datetime import date, datetime, time

from django.http import HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.returns import sign_in_redirect
from cya.core import admin_pages
from cya.core.audit_commands import CommandDenied, CommandRefused, OperationConflict
from cya.equipment_maintenance import schedules
from cya.equipment_maintenance.change_pages import (
    STALE_EFFECT,
    Confirmation,
    confirm_page,
    due_after,
    item_names,
)
from cya.equipment_maintenance.checklist_pages import _asset, sees_module
from cya.equipment_maintenance.models import (
    FIRST_DATES,
    MAX_EVERY,
    EquipmentChecklist,
    EquipmentChecklistEnd,
    EquipmentChecklistOpen,
)
from cya.equipment_maintenance.schedule_words import DAY_NAMES, schedule_text, schedule_words
from cya.maintenance.check_gate import equipment_checks_page
from cya.maintenance.check_policy import check_access
from cya.maintenance.check_schedule import DAY, HOUR, starting_window
from cya.maintenance.rule_pages import module_nav
from cya.routing.modules import EQUIPMENT_MAINTENANCE
from cya.shell import navigation
from cya.shell.views import deny_section

logger = logging.getLogger(__name__)
SHOWN_DUE_TIMES = 3
MINUTE = 60
REPEATS = (
    ("daily", "Every day"),
    ("days_of_week", "On chosen days of the week"),
    ("days", "Every set number of days"),
    ("months", "Every set number of months"),
)
UNITS = (("hours", "Hours", HOUR), ("days", "Days", DAY), ("minutes", "Minutes", MINUTE))
SECONDS = {name: seconds for name, _label, seconds in UNITS}
RELOAD = "Reload the page before trying again."
UNCONFIRMED = f"The change could not be confirmed. {RELOAD}"
FIELD_MESSAGES = {
    "repeat": "Choose how the check repeats.",
    "weekdays": (
        "Choose at least one day for a schedule on chosen days of the week, and none for any other."
    ),
    "every": (
        f"Enter a whole number from 1 to {MAX_EVERY['days']} days or {MAX_EVERY['months']} months, "
        "and leave it empty for a schedule that does not count days or months."
    ),
    "first_date": (
        f"Enter a first date from {FIRST_DATES[0].year} to {FIRST_DATES[1].year}, as a date."
    ),
    "due_time": "Enter the time of day at which the check is due.",
    "window_seconds": "Enter the time before as a whole number, 0 or more.",
    "grace_seconds": "Enter the time after as a whole number, 0 or more.",
    "effective_at": "Enter a valid date and time from which this applies, or leave it empty.",
    "reason": "Enter a reason of at most 2000 characters.",
}
REFUSALS = {
    "ASSET_NOT_FOUND": "That asset was not found.",
    "ASSET_RETIRED": "The schedule of a retired or written-off asset cannot be changed.",
    "CHECKLIST_ENDED_OR_CHANGED": f"That checklist is no longer in use. {RELOAD}",
    "INVALID_CHECKLIST_REFERENCE": f"The checklist reference is invalid. {RELOAD}",
    "INVALID_SCHEDULE_REVISION": f"The schedule reference is invalid. {RELOAD}",
    "STALE_CHECK_SCHEDULE": f"Someone else changed this schedule. {RELOAD}",
    "SCHEDULE_OVERLAP": (
        "The time after one check would reach the time before the next one. Together they must be "
        "less than the shortest time between two due dates."
    ),
    "EFFECTIVE_TIME_IN_PAST": (
        "A schedule cannot apply from a time in the past. Leave the time empty for at once."
    ),
    "SCHEDULED_CHANGE_BLOCKS_EARLIER": (
        "A later change is already waiting. Choose a time after it takes effect."
    ),
    "NO_CHANGE": "This is already the schedule. Nothing would change.",
    "NO_CHECK_SCHEDULE": f"This checklist has no schedule to end. {RELOAD}",
    "STALE_EFFECT": STALE_EFFECT,
}
CONFLICTS = {
    "CHECKLIST_ENDED_OR_CHANGED",
    "NO_CHANGE",
    "NO_CHECK_SCHEDULE",
    "SCHEDULED_CHANGE_BLOCKS_EARLIER",
    "STALE_CHECK_SCHEDULE",
    "STALE_EFFECT",
}
# After these the page has to be loaded again; every other refusal can be corrected in place.
STALE = {"CHECKLIST_ENDED_OR_CHANGED", "NO_CHECK_SCHEDULE", "STALE_CHECK_SCHEDULE"}
SET_FIELDS = (
    "repeat",
    "every",
    "first_date",
    "due_time",
    "window_amount",
    "window_unit",
    "grace_amount",
    "grace_unit",
    "effective_at",
)
END_FIELDS = ("reason", "end_effective_at")
REFERENCES = ("checklist_id", "expected_revision")
SENT_WITH_EVERY_FORM = {"csrfmiddlewaretoken", "operation_id", "effect", *REFERENCES}
WHOLE = re.compile(r"[0-9]{1,9}", re.ASCII)
NOTICES = {"set": "Schedule saved.", "ended": "Schedule ended."}


class _Unreadable(ValueError):
    """A form field that is not even of its kind; ``field`` places the message."""

    def __init__(self, field):
        super().__init__(field)
        self.field = field


def _described(row, ended=None):
    values = {
        "revision": row.revision,
        "effective_at": row.effective_at,
        "never": ended is not None and row.effective_at > ended.recorded_at,
        "ended": row.event == "ENDED",
        "zone_changed": row.actor_user_id is None,
        "zone": row.zone,
        "reason": row.reason,
    }
    if row.event == "SET":
        values.update(schedule_words(row))
    return values


# The form


def _amount(seconds):
    """(amount, unit) in the largest unit that keeps it whole."""
    if seconds:
        for name in ("days", "hours", "minutes"):
            if seconds % SECONDS[name] == 0:
                return str(seconds // SECONDS[name]), name
    return "0", "hours"


def _form_of(row):
    """The form's values: those of a set schedule, or an empty form."""
    if row is None or row.event != "SET":
        return {"repeat": "daily", "window_unit": "hours", "grace_unit": "hours", "weekdays": ()}
    window, grace = _amount(row.window_seconds), _amount(row.grace_seconds)
    return {
        "repeat": row.repeat,
        "weekdays": tuple(map(str, schedules.schedule_of(row).repetition.weekdays)),
        "every": "" if row.every is None else str(row.every),
        "first_date": row.first_date.isoformat(),
        "due_time": row.due_time.isoformat("minutes"),
        "window_amount": window[0],
        "window_unit": window[1],
        "grace_amount": grace[0],
        "grace_unit": grace[1],
    }


def _whole(raw, field):
    if not WHOLE.fullmatch(raw):
        raise _Unreadable(field)
    return int(raw)


def _local_datetime(raw):
    """A naive local date and time, or None for at once."""
    if not raw:
        return None
    if not admin_pages.LOCAL_DATETIME.fullmatch(raw):
        raise _Unreadable("effective_at")
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        raise _Unreadable("effective_at") from None


def posted_first_date(post):
    try:
        return date.fromisoformat(post.get("first_date", "").strip())
    except ValueError:
        raise _Unreadable("first_date") from None


def posted_repetition(post, first_date):
    """The values of ``build_schedule`` from the form, which counts from this first date.

    An empty time before or after is the starting one of EQC-8 for this repetition. A time that
    was entered is never replaced.
    """
    text = {name: post.get(name, "").strip() for name in SET_FIELDS}
    try:
        due_time = time.fromisoformat(text["due_time"])
    except ValueError:
        raise _Unreadable("due_time") from None
    values = {
        "repeat": text["repeat"],
        "weekdays": [_whole(day, "weekdays") for day in post.getlist("weekdays")],
        "every": _whole(text["every"], "every") if text["every"] else None,
        "first_date": first_date,
        "due_time": due_time,
    }
    seconds = {}
    for name in ("window", "grace"):
        amount, unit = text[f"{name}_amount"], text[f"{name}_unit"]
        if unit not in SECONDS:
            raise _Unreadable(f"{name}_seconds")
        seconds[name] = _whole(amount, f"{name}_seconds") * SECONDS[unit] if amount else None
    if None in seconds.values():
        # Refuses a repetition that has no starting time, with the field that is wrong.
        schedule = schedules.build_schedule(**values, window_seconds=0, grace_seconds=0)
        usual = starting_window(schedule.repetition)
        seconds = {name: usual if value is None else value for name, value in seconds.items()}
    return {**values, "window_seconds": seconds["window"], "grace_seconds": seconds["grace"]}


def _posted_schedule(post):
    """The command's values from the form of this page."""
    effective_at = _local_datetime(post.get("effective_at", "").strip())
    return {**posted_repetition(post, posted_first_date(post)), "effective_at": effective_at}


# Pages


def _open(request, asset_id):
    """(asset id, None) for someone who may see checks of assets, or (None, the response)."""
    user = request.cya_user
    if user is None:
        return None, sign_in_redirect(request)
    access = check_access(user)
    if not access.may("see_equipment_checks"):
        roles = navigation.roles_for(user)
        return None, deny_section(request, user, roles, "VIEW_EQUIPMENT_CHECK_SCHEDULE")
    asset_id, record = _asset(request, asset_id)
    request._equipment_check_access, request._equipment_check_asset = access, record
    return asset_id, None


def _checklist(organization_id, asset_id):
    """(the asset's checklist in use or else its last one, whether it is in use)."""
    named = {"organization_id": organization_id, "asset_id": asset_id}
    opened = EquipmentChecklistOpen.objects.filter(**named).first()
    if opened:
        return str(opened.checklist_id), True
    last = EquipmentChecklist.objects.filter(**named).order_by("-recorded_at", "-id").first()
    return (str(last.id) if last else None), False


def _page(request, asset_id, *, failed=None, form=None, end=None):
    """The page; after a refusal with what was sent, never with newer references (issue #833)."""
    access, record = request._equipment_check_access, request._equipment_check_asset
    organization_id = str(request.cya_user.organization_id)
    checklist_id, in_use = _checklist(organization_id, asset_id)
    rows = schedules.revisions(organization_id, checklist_id) if checklist_id else []
    now = timezone.now()
    current = schedules.in_force(rows, now)
    latest = rows[-1] if rows else None
    status, error, field, stale = failed or (200, None, None, False)
    sent = {name: request.POST.get(name, "") for name in REFERENCES}
    fresh = {"checklist_id": checklist_id if in_use else "", "expected_revision": str(len(rows))}
    ended = None
    if checklist_id and not in_use:
        ended = EquipmentChecklistEnd.objects.filter(
            organization_id=organization_id, checklist_id=checklist_id
        ).first()
    context = {
        "title": f"Check schedule · {record.name}",
        "record": record,
        "asset_id": asset_id,
        "checklist_in_use": in_use,
        "checklist_ended": ended,
        "can_change": access.may("set_up_equipment_checks"),
        "current": _described(current) if current else None,
        "waiting": [_described(row) for row in rows if in_use and row.effective_at > now],
        "starts_later": in_use and any(r.event == "SET" and r.effective_at > now for r in rows),
        "history": [_described(row, ended) for row in reversed(rows)],
        "due_times": (
            schedules.next_due_times(rows, now, SHOWN_DUE_TIMES) if in_use and record.active else []
        ),
        "is_set": latest is not None and latest.event == "SET",
        "form": form or _form_of(latest),
        "end": end or {},
        "references": sent if failed else fresh,
        "repeats": REPEATS,
        "units": UNITS,
        "day_names": [(str(number), name) for number, name in enumerate(DAY_NAMES)],
        "first_dates": [day.isoformat() for day in FIRST_DATES],
        "max_every": MAX_EVERY,
        "error": error,
        "error_field": field,
        "end_failed": end is not None,
        # Also when only a value was wrong, if the schedule has changed since the form was made.
        "reload_required": bool(failed) and (stale or sent != fresh),
        "notice": NOTICES.get(request.GET.get("result")) if request.method == "GET" else None,
        "operation_ids": {name: admin_pages.new_operation_id() for name in ("set", "end")},
        "sees_module": sees_module(access),
        "cya_module_nav": module_nav(EQUIPMENT_MAINTENANCE, access.groups, "assets"),
    }
    return render(request, "equipment_maintenance/check_schedule.html", context, status=status)


def _failed(refusal):
    """(status, message, field, whether to load the page again) for a refusal."""
    code, field = refusal.reason_code, getattr(refusal, "field", None)
    field = "grace_seconds" if field == "overlap" else field
    message = REFUSALS.get(code) or FIELD_MESSAGES.get(field, "The request was not valid.")
    return (409 if code in CONFLICTS else 400), message, field, code in STALE


def _answer(request, command, refused, values):
    """(what the command answers, None), or (None, what the page shows for its refusal)."""
    operation_id = admin_pages.operation_id_from(request)
    if operation_id is None:
        return None, (400, RELOAD, None, True)
    context = {
        **admin_pages.context_ids(request.cya_user),
        "user": request.cya_user,
        "operation_id": operation_id,
    }
    try:
        return command(**values, **context), None
    except CommandDenied:
        return None, (403, "Not permitted.", None, False)
    except CommandRefused as refusal:
        return None, refused(refusal)
    except OperationConflict:
        return None, (409, RELOAD, None, True)
    except admin_pages.UNAVAILABLE as error:
        logger.error("equipment check schedule change unavailable (%s)", type(error).__name__)
        return None, (503, UNCONFIRMED, None, True)


def _run(request, command, *, refused=_failed, **values):
    """None when the command ran, or what the page shows for its refusal.

    ``refused`` words a refusal; without it, one of a schedule.
    """
    result, failed = _answer(request, command, refused, values)
    if failed:
        return failed
    return (409, RELOAD, None, True) if result.operation_reused else None


def _change(request, asset_id, command, values, confirmation, result):
    """(the response, None), or (None, what the page shows for a refusal).

    The response is the step that shows the effect, or when that was confirmed, the page with the
    change made. ``confirmation(row)`` words the revision that the change adds.
    """
    access = request._equipment_check_access
    stale = False
    # Someone who may not change it gets the command's own refusal, which is recorded.
    if "effect" in request.POST or not access.may("set_up_equipment_checks"):
        failed = _run(request, command, **values, effect=request.POST.get("effect"))
        if failed is None:
            return _done(asset_id, result), None
        stale = failed[1] == STALE_EFFECT
        if not stale:
            return None, failed
    effect, failed = _answer(request, command, _failed, {**values, "preview": True})
    if failed:
        # The command refuses it too, and records that. No effect has this digest.
        return None, _run(request, command, **values, effect="") or failed
    organization_id = str(request.cya_user.organization_id)
    checklist_id = effect.change.checklist_id
    rows = [*schedules.revisions(organization_id, checklist_id), effect.change.schedule]
    page = confirm_page(
        request,
        access,
        confirmation(effect.change.schedule),
        effect,
        names=item_names(organization_id, checklist_id),
        due_times=due_after(effect, rows),
        stale=stale,
    )
    return page, None


def _words(request, asset_id, **values):
    return Confirmation(
        title=f"Check schedule · {request._equipment_check_asset.name}",
        back=reverse("equipment-check-schedule", args=[asset_id]),
        **values,
    )


def _references(request, asset_id, allowed):
    """The command's references from the form, or the refusal of a form that is not this page's."""
    revision = request.POST.get("expected_revision", "")
    if set(request.POST) - SENT_WITH_EVERY_FORM - allowed or not WHOLE.fullmatch(revision):
        return None, (400, f"The form was not valid. {RELOAD}", None, True)
    return {
        "asset_id": asset_id,
        "checklist_id": request.POST.get("checklist_id", ""),
        "expected_revision": int(revision),
    }, None


def _done(asset_id, result):
    url = reverse("equipment-check-schedule", args=[asset_id])
    return HttpResponseRedirect(f"{url}?result={result}")


@never_cache
@equipment_checks_page
@require_http_methods(["GET", "HEAD"])
def schedule(request, asset_id):
    asset_id, response = _open(request, asset_id)
    return response or _page(request, asset_id)


@never_cache
@equipment_checks_page
@require_http_methods(["POST"])
def set_schedule(request, asset_id):
    asset_id, response = _open(request, asset_id)
    if response:
        return response
    references, failed = _references(request, asset_id, {*SET_FIELDS, "weekdays"})
    if not failed:
        try:
            values = _posted_schedule(request.POST)
        except _Unreadable as unreadable:
            failed = (400, FIELD_MESSAGES[unreadable.field], unreadable.field, False)
        except CommandRefused as refusal:
            failed = _failed(refusal)
        else:

            def words(row):
                changed = row.revision > 1
                return _words(
                    request,
                    asset_id,
                    heading="Change to this schedule" if changed else "Set this schedule",
                    summary=(schedule_text(row),),
                    button="Change the schedule" if changed else "Set the schedule",
                    after="Later checks are due under this schedule only.",
                )

            response, failed = _change(
                request,
                asset_id,
                schedules.set_check_schedule,
                {**references, **values},
                words,
                "set",
            )
    if failed:
        form = {name: request.POST.get(name, "") for name in SET_FIELDS}
        form["weekdays"] = tuple(request.POST.getlist("weekdays"))
        return _page(request, asset_id, failed=failed, form=form)
    return response


@never_cache
@equipment_checks_page
@require_http_methods(["POST"])
def end_schedule(request, asset_id):
    asset_id, response = _open(request, asset_id)
    if response:
        return response
    references, failed = _references(request, asset_id, set(END_FIELDS))
    end = {name: request.POST.get(name, "") for name in END_FIELDS}
    if not failed:
        try:
            effective_at = _local_datetime(end["end_effective_at"].strip())
        except _Unreadable as unreadable:
            failed = (400, FIELD_MESSAGES[unreadable.field], unreadable.field, False)
        else:

            def words(row):
                return _words(
                    request,
                    asset_id,
                    heading="End the schedule",
                    summary=(f"Reason: {row.reason}",),
                    button="End the schedule",
                    after="No later check is due. The asset can still be checked at any time.",
                )

            values = {**references, "reason": end["reason"], "effective_at": effective_at}
            response, failed = _change(
                request, asset_id, schedules.end_check_schedule, values, words, "ended"
            )
    if failed:
        return _page(request, asset_id, failed=failed, end=end)
    return response
