"""The step that shows what a change does to what is owed, before it is made (SPEC CFG-6, EQC-9).

It is another stage of the setup pages of the schedule and the checklist. Its form repeats what was
sent, with the digest of the effect that it shows. The command refuses when the effect is no longer
the same, and the page then shows the new one.
"""

from dataclasses import dataclass

from django.shortcuts import render

from cya.core import admin_pages
from cya.equipment_maintenance.check_windows import local_date
from cya.equipment_maintenance.models import (
    EquipmentChecklistVersion,
    EquipmentChecklistVersionItem,
)
from cya.equipment_maintenance.schedules import next_due_times
from cya.maintenance.rule_pages import module_nav
from cya.routing.modules import EQUIPMENT_MAINTENANCE

STALE_EFFECT = (
    "This is not what the page showed: a check was recorded, a due time has passed or a value of the "
    "change is different. Look at it again."
)
NOT_SENT_AGAIN = {"csrfmiddlewaretoken", "operation_id", "effect"}
SHOWN_DUE_TIMES = 3
NAMED = 5  # Up to this many items are named in the sentence itself.


@dataclass(frozen=True)
class Confirmation:
    """The words of one change: where it goes back to, what it is, and what its button says."""

    title: str
    back: str  # an address
    heading: str
    summary: tuple[str, ...]
    button: str
    after: str = ""  # what holds for every later due time


def _items(item_ids, names):
    found = sorted((names.get(item_id, "A new item") for item_id in item_ids), key=str.casefold)
    return {"count": len(found), "names": found, "inline": len(found) <= NAMED}


def _outcomes(effect, names):
    """The outcomes in words of their own for the template, those that change first."""
    order = {"MISSED": 0, "DROPPED": 1, "NEW": 2, "OWED": 3}
    return [
        {
            "due_at": each.due_at,
            "kind": each.kind,
            "until": each.until,
            "items": _items(each.items, names),
        }
        for each in sorted(effect.outcomes, key=lambda each: (order[each.kind], each.due_at))
    ]


def item_names(organization_id, checklist_id, *, version_id=None):
    """{item id: its newest name} on the checklist, or its name in one version."""
    versions = EquipmentChecklistVersion.objects.filter(
        organization_id=organization_id, checklist_id=checklist_id
    )
    if version_id is not None:
        versions = versions.filter(pk=version_id)
    revision = dict(versions.values_list("pk", "revision"))
    rows = EquipmentChecklistVersionItem.objects.filter(
        organization_id=organization_id, version_id__in=revision
    ).values_list("version_id", "item_id", "name")
    ordered = sorted(rows, key=lambda row: revision[row[0]])
    return {str(item_id): name for _version_id, item_id, name in ordered}


def due_after(effect, rows):
    """The next due times from when the change applies, under these revisions of the schedule."""
    if not rows or rows[-1].event != "SET":
        return []
    return [
        {
            "due_at": due.due_at,
            "opens_at": due.opens_at,
            "grace_until": due.grace_until,
            "checked": effect.checked.get(local_date(rows[-1], due.due_at)),
        }
        for due in next_due_times(rows, effect.at, SHOWN_DUE_TIMES)
    ]


def confirm_page(request, access, confirmation, effect, *, names, due_times=(), stale=False):
    """Show the effect, with a form that makes the change exactly as it was sent."""
    context = {
        "title": confirmation.title,
        "confirmation": confirmation,
        "later": effect.at if effect.at > effect.now else None,
        "outcomes": _outcomes(effect, names),
        "due_times": due_times,
        "sent": [
            (name, value)
            for name, values in request.POST.lists()
            if name not in NOT_SENT_AGAIN
            for value in values
        ],
        "operation_id": admin_pages.new_operation_id(),
        "effect": effect.digest,
        "error": STALE_EFFECT if stale else None,
        "cya_module_nav": module_nav(EQUIPMENT_MAINTENANCE, access.groups, "assets"),
    }
    return render(
        request,
        "equipment_maintenance/change_confirm.html",
        context,
        status=409 if stale else 200,
    )
