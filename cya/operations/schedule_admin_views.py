"""Check schedule slots (SPEC 5.2, §3.3 "Configure schedules"; issue #874).

Administrators (configure_schedules_thresholds_notifications) create a schedule slot, rename one,
and change one's times, from now or from a later station-local date and time. Anyone else gets 403
and an audited denial, and the command refuses a direct post the same way.

A change appends a revision (cya.schedules.commands.publish_rule); earlier revisions are never
edited or removed. The vehicles that have used the slot are then reconciled, so their upcoming
inspections follow the new times; one whose window is already open stays as it was.

People see and choose a slot's name; the key that identifies it is generated when the slot is
created and shown only on the slot's own page, for vehicle files (cya.schedules.names, issue #878).

The form carries the revision it was drawn from and an operation id, so a page left open cannot
overwrite a newer change and a resubmitted form replays rather than repeats; the replay retries the
reconciliation.
"""

import logging
from datetime import date, time
from urllib.parse import urlencode

from django.db.models import Max
from django.http import Http404, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from cya.accounts.models import Organization
from cya.checklists.aliases import fold
from cya.core.audit_commands import CommandDenied, OperationConflict
from cya.kits import admin_pages
from cya.kits.views import UNAVAILABLE, _context_ids
from cya.obligations.generation import reconcile_vehicle
from cya.obligations.models import RequirementBinding
from cya.schedules.commands import ScheduleRefused, publish_rule, rename_slot
from cya.schedules.engine import Rule
from cya.schedules.models import MAX_SLOT_NAME, ScheduleRule
from cya.schedules.names import NameRefused, generated_key, latest_name, slot_names

logger = logging.getLogger(__name__)

ACTION = "configure_schedules_thresholds_notifications"
DENIAL = "CONFIGURE_CHECK_SCHEDULES"
SAVED = "Saved."
INVALID = "The form was not valid; reload the page and try again"
RENAMED = "The name was changed."
NOT_RECONCILED = "Saved. Some upcoming inspections could not be updated yet; the next scheduled run updates them."
MAX_WINDOW_MINUTES = 7 * 24 * 60
MAX_INTERVAL_DAYS = 3660
RECURRENCE_LABELS = (
    ("DAILY", "Every day"),
    ("WEEKDAY", "Weekdays (Monday to Friday)"),
    ("WEEKEND", "Weekends (Saturday and Sunday)"),
    ("INTERVAL", "Every few days, counted from a date"),
)
FIELDS = ("name", "recurrence", "wall_time", "interval_days", "anchor_date", "early", "grace")


def _whole(value, low, high, message):
    if not (value.isascii() and value.isdigit() and len(value) <= 6) or not (
        low <= int(value) <= high
    ):
        raise ScheduleRefused(message)
    return int(value)


def _rule(form, zone, effective_at):
    """The rule the form describes; ScheduleRefused names the field that is wrong."""
    recurrence = form["recurrence"]
    if recurrence not in dict(RECURRENCE_LABELS):
        raise ScheduleRefused("Choose how often the check is due")
    try:
        wall_time = time.fromisoformat(form["wall_time"])
    except ValueError:
        raise ScheduleRefused("Enter the time the check is due") from None
    if wall_time.tzinfo is not None:
        raise ScheduleRefused("Enter the time the check is due")
    interval_days = anchor_date = None
    if recurrence == "INTERVAL":
        interval_days = _whole(
            form["interval_days"],
            1,
            MAX_INTERVAL_DAYS,
            f"Enter the number of days, from 1 to {MAX_INTERVAL_DAYS}",
        )
        try:
            anchor_date = date.fromisoformat(form["anchor_date"])
        except ValueError:
            raise ScheduleRefused("Enter the date to count the days from") from None
    early, grace = (
        _whole(
            form[name],
            0,
            MAX_WINDOW_MINUTES,
            f"Enter {label} in minutes, from 0 to {MAX_WINDOW_MINUTES}",
        )
        * 60
        for name, label in (("early", "the early window"), ("grace", "the grace time"))
    )
    return Rule(
        zone=zone,
        wall_time=wall_time,
        effective_at=effective_at,
        recurrence=recurrence,
        early_seconds=early,
        grace_seconds=grace,
        interval_days=interval_days,
        anchor_date=anchor_date,
    )


def _revisions(org):
    """{slot: its revisions, newest first}, for at most LIST_LIMIT slots."""
    names = [
        row["slot"]
        for row in ScheduleRule.objects.filter(organization_id=org)
        .values("slot")
        .annotate(top=Max("revision"))
        .order_by("slot")[: admin_pages.LIST_LIMIT]
    ]
    found = {name: [] for name in names}
    for row in ScheduleRule.objects.filter(organization_id=org, slot__in=names).order_by(
        "-revision"
    ):
        found[row.slot].append(row)
    return found


def _vehicle_counts(org, now):
    """{slot: how many vehicles are bound to it now, or are scheduled to be}.

    A binding is effective-dated: the latest revision effective at an instant decides. So a
    vehicle counts if that revision binds it now, or if a later one will.
    """
    in_force, later = {}, set()
    for vehicle, template, slot, action, effective_at in (
        RequirementBinding.objects.filter(organization_id=org)
        .order_by("revision")
        .values_list("vehicle_id", "template_id", "slot", "action", "effective_at")
    ):
        if effective_at <= now:
            in_force[(vehicle, template, slot)] = action
        elif action == "BIND":
            later.add((vehicle, template, slot))
    later.update(chain for chain, action in in_force.items() if action == "BIND")
    vehicles = {}
    for vehicle, _template, slot in later:
        vehicles.setdefault(slot, set()).add(vehicle)
    return {slot: len(found) for slot, found in vehicles.items()}


def _describe(rule):
    if rule.recurrence == "INTERVAL":
        every = f"Every {rule.interval_days} days from {rule.anchor_date.isoformat()}"
    else:
        every = dict(RECURRENCE_LABELS)[rule.recurrence]
    return {
        "every": every,
        "wall_time": rule.wall_time,
        "early": rule.early_seconds // 60,
        "grace": rule.grace_seconds // 60,
        "effective_at": rule.effective_at,
    }


def _rows(org, now):
    counts = _vehicle_counts(org, now)
    found = _revisions(org)
    names = slot_names(org, found)
    rows = []
    for slot, revisions in found.items():
        current = next((r for r in revisions if r.effective_at <= now), None)
        later = sorted((r for r in revisions if r.effective_at > now), key=lambda r: r.revision)
        rows.append(
            {
                "slot": slot,
                "name": names[slot],
                "current": _describe(current) if current else None,
                "later": [_describe(r) for r in later],
                "vehicles": counts.get(slot, 0),
            }
        )
    return sorted(rows, key=lambda row: (fold(row["name"]), row["slot"]))


def _defaults(rule):
    """The form for a new slot (rule None), or for changing the slot from its latest revision."""
    if rule is None:
        return {
            **dict.fromkeys(FIELDS, ""),
            "recurrence": "DAILY",
            "early": "60",
            "grace": "60",
            "when": "now",
            "at": "",
        }
    return {
        "recurrence": rule.recurrence,
        "wall_time": rule.wall_time.isoformat("minutes"),
        "interval_days": rule.interval_days or "",
        "anchor_date": rule.anchor_date.isoformat() if rule.anchor_date else "",
        "early": str(rule.early_seconds // 60),
        "grace": str(rule.grace_seconds // 60),
        "when": "now",
        "at": "",
    }


def _latest(org, slot):
    return ScheduleRule.objects.filter(organization_id=org, slot=slot).order_by("-revision").first()


def _page(
    request,
    org,
    *,
    changing=None,
    form=None,
    rename=None,
    status=200,
    errors=None,
    expected=None,
):
    """The list with the form for a new slot, or for the slot being changed.

    form and rename are what was posted in a refused schedule or name form, to show again.
    """
    now = timezone.now()
    saved = request.GET.get("saved")
    named = latest_name(org, changing.slot) if changing else None
    shown = slot_names(org, [changing.slot])[changing.slot] if changing else None
    context = {
        "title": "Check schedules",
        "rows": _rows(org, now),
        "changing": changing.slot if changing else None,
        "changing_name": shown,
        # A refused name form keeps the revision it was drawn from, as the schedule form does.
        "rename": rename or {"name": shown, "expected": named.revision if named else 0},
        "rename_operation_id": admin_pages.new_operation_id(),
        "max_name": MAX_SLOT_NAME,
        "form": form or _defaults(changing),
        "expected_revision": (
            expected if expected is not None else (changing.revision if changing else 0)
        ),
        "operation_id": admin_pages.new_operation_id(),
        "recurrences": RECURRENCE_LABELS,
        "zone": timezone.get_current_timezone_name(),
        "max_window": MAX_WINDOW_MINUTES,
        "max_interval": MAX_INTERVAL_DAYS,
        "errors": errors or [],
        "saved": {"1": SAVED, "renamed": RENAMED, "partial": NOT_RECONCILED}.get(saved, ""),
    }
    return render(request, "operations/admin_schedules.html", context, status=status)


def _reconcile(org, slot):
    """Update the upcoming inspections of the vehicles that have used the slot."""
    vehicles = (
        RequirementBinding.objects.filter(organization_id=org, slot=slot)
        .values_list("vehicle_id", flat=True)
        .distinct()
    )
    complete = True
    for vehicle_id in sorted(str(v) for v in vehicles):
        try:
            failures = reconcile_vehicle(org, vehicle_id).failures
        except UNAVAILABLE as error:  # the revision is already saved; say so rather than fail
            logger.error(
                "obligation reconciliation unavailable after schedule change: vehicle %s (%s)",
                vehicle_id,
                type(error).__name__,
            )
            complete, failures = False, []
        for failure in failures:
            complete = False
            logger.error(
                "obligation reconciliation failed after schedule change: vehicle %s due %s: %s",
                failure.vehicle_id,
                failure.due_at.isoformat(),
                failure.error,
            )
    return complete


def _publish(user, post, form, expected, operation_id, slot):
    """Publish what the form describes, naming a new slot; returns the command's result."""
    org = str(user.organization_id)
    at = admin_pages.local_effective_at(post, ScheduleRefused)
    now = timezone.now()
    zone = Organization.objects.get(pk=org).station_zone
    return publish_rule(
        slot=slot,
        name=None if expected else form["name"],
        rule=_rule(form, zone, at or now),
        effective_now=at is None,
        expected_revision=expected,
        **{**_context_ids(user), "operation_id": operation_id},
    )


def _number(raw):
    return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 9 else None


def _run(request, render_error, call):
    """(the command's result, None) on success, else (None, the error response)."""
    try:
        result = call()
    except (ScheduleRefused, NameRefused) as error:
        return None, render_error(400, str(error))
    except ValueError:
        return None, render_error(400, INVALID)
    except CommandDenied:
        return None, render(request, "shell/forbidden.html", {"title": "Not permitted"}, status=403)
    except OperationConflict:
        return None, render_error(409, admin_pages.REUSED)
    except UNAVAILABLE as error:
        logger.error("schedule change unavailable (%s)", type(error).__name__)
        return None, render_error(503, "The change could not be completed; nothing was changed.")
    if result.operation_reused:
        return None, render_error(409, admin_pages.REUSED)
    return result, None


def _saved(state):
    return HttpResponseRedirect(reverse("check-schedules") + "?" + urlencode({"saved": state}))


def _rename(request, user, org):
    slot = request.POST.get("slot", "")
    changing = _latest(org, slot)
    if changing is None:
        raise Http404("no such schedule slot")
    name = request.POST.get("name", "")
    expected = _number(request.POST.get("expected_name_revision", ""))
    operation_id = admin_pages.operation_id_from(request)

    def render_error(status, message):
        rename = None if expected is None else {"name": name, "expected": expected}
        return _page(
            request, org, changing=changing, rename=rename, status=status, errors=[message]
        )

    if operation_id is None or expected is None:
        return render_error(400, INVALID)
    _result, failed = _run(
        request,
        render_error,
        lambda: rename_slot(
            slot=slot,
            name=name,
            expected_revision=expected,
            **{**_context_ids(user), "operation_id": operation_id},
        ),
    )
    return failed or _saved("renamed")


@never_cache
@require_http_methods(["GET", "POST"])
def schedules(request):
    allowed, refused = admin_pages.allowed(request, ACTION, DENIAL)
    if refused:
        return refused
    user, _roles = allowed
    org = str(user.organization_id)
    if request.method == "GET":
        slot = request.GET.get("slot")
        changing = _latest(org, slot) if slot else None
        if slot and changing is None:
            raise Http404("no such schedule slot")
        return _page(request, org, changing=changing)

    if request.POST.get("stage") == "rename":
        return _rename(request, user, org)
    form = {name: request.POST.get(name, "").strip() for name in (*FIELDS, "when", "at")}
    slot = request.POST.get("slot", "")
    operation_id = admin_pages.operation_id_from(request)
    expected = _number(request.POST.get("expected_revision", ""))

    def render_error(status, message):
        changing = _latest(org, slot) if expected else None
        # The form keeps the revision it was drawn from, so sending it again still refuses
        # to overwrite a change made since.
        return _page(
            request,
            org,
            changing=changing,
            form=form,
            status=status,
            errors=[message],
            expected=expected,
        )

    if operation_id is None or expected is None:
        return render_error(400, INVALID)
    if expected == 0:
        slot = generated_key(form["name"], operation_id)
    _result, failed = _run(
        request,
        render_error,
        lambda: _publish(user, request.POST, form, expected, operation_id, slot),
    )
    if failed:
        return failed
    # A replay reconciles too (it is idempotent): the first attempt may have saved the revision
    # and then failed to update some vehicles.
    return _saved("1" if _reconcile(org, slot) else "partial")
