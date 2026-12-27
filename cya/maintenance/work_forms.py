"""Reading the work and reading forms, and saying in words why one was refused (issue #808)."""

from cya.core import admin_pages
from cya.maintenance import rule_forms
from cya.maintenance.rules import RuleRefused
from cya.maintenance.vehicles import ReadingRefused
from cya.maintenance.work import WorkText
from cya.shell.templatetags.station_time import station_strftime

KIND_LABELS = (("PREVENTIVE", "Preventive"), ("REPAIR", "Repair"), ("OTHER", "Other"))
METERS = {"odometer": "Odometer", "hours": "Engine hours"}
SOURCE_LABELS = {
    "LIVE": "Ambulance check",
    "PAPER": "Paper form",
    "MAINTENANCE": "Vehicle maintenance",
}
STATUS_LABELS = {
    "EFFECTIVE": ("In use", "ok"),
    "INVALIDATED": ("Invalidated", "neutral"),
    "REPLACED": ("Replaced", "neutral"),
}
ANOMALY_TEXT = {
    "LOWER": "it is lower than the reading before it",
    "JUMP": "it is much higher than the reading before it",
    "HIGHER_THAN_NEXT": "it is higher than the reading after it",
    "FAR_BELOW_NEXT": "it is much lower than the reading after it",
}
FIELD_ERRORS = {
    "kind": "Choose what kind of work it was.",
    "performed_at": "Enter the date and time the work was done.",
    "taken_at": "Enter the date and time the reading was taken.",
    "description": "Describe the work, in at most 4,000 characters.",
    "performed_by": "Enter who did the work, in at most 200 characters.",
    "rules": "Choose the rules again. One of them is no longer available.",
    "reason": "Enter a reason.",
    "odometer": "Enter the odometer reading as a number with at most one decimal place.",
    "hours": "Enter the engine hours as a number with at most one decimal place.",
    "problem": "Choose a problem of this vehicle.",
}
REFUSALS = {
    "DONE_IN_FUTURE": "The work cannot have been done in the future. Check the date and time.",
    "TAKEN_IN_FUTURE": "The reading cannot be from the future. Check the date and time.",
    "RULE_NOT_FOUND": FIELD_ERRORS["rules"],
    "RULE_ENDED": "One of the chosen rules has ended. Restart it first, or leave it out.",
    "DRAFT_NOT_FOUND": "This draft is no longer available.",
    "DRAFT_CLOSED": "This draft was already posted or cancelled.",
    "STALE_DRAFT": "Someone else changed this draft. Reload the page to see it, then try again.",
    "WORK_NOT_FOUND": "This work record is no longer available.",
    "WORK_VOIDED": "This work record was voided, so it cannot be changed.",
    "STALE_WORK": "Someone else changed this work. Reload the page to see it, then try again.",
    "WORK_HAS_READING": "The work now has a reading of this kind. Reload the page to see it.",
    "PROBLEM_NOT_FOUND": FIELD_ERRORS["problem"],
    "NO_CHANGE": "Nothing is different from what is saved.",
    "READING_NOT_FOUND": "This reading is no longer available.",
    "READING_NOT_YOURS": "Only the person who entered a reading can correct or replace it.",
    "READING_IS_YOURS": "You entered this reading. Correct it instead.",
    "READING_NOT_FROM_MAINTENANCE": "This reading was entered in Ambulance checks. Change it there.",
    "READING_NOT_EFFECTIVE": "This reading is no longer in use. Reload the page to see why.",
    "READING_CHANGED": "This reading was corrected meanwhile. Reload the page, then try again.",
    "REASON_REQUIRED": FIELD_ERRORS["reason"],
    "VEHICLE_NOT_FOUND": "This vehicle is no longer available.",
    "INVALID_REQUEST": "Check the form and try again.",
}
CONFLICTS = frozenset(
    {
        "ANOMALY_CONFIRMATION_REQUIRED",
        "DRAFT_CLOSED",
        "NO_CHANGE",
        "READING_CHANGED",
        "READING_NOT_EFFECTIVE",
        "RULE_ENDED",
        "STALE_DRAFT",
        "STALE_WORK",
        "WORK_HAS_READING",
        "WORK_VOIDED",
    }
)
INVALID = ("INVALID_WORK", "INVALID_READING", "INVALID_TIME")


def refusal(refused):
    """(status, words, the refusal) for a page."""
    code, field = refused.reason_code, getattr(refused, "field", None)
    status = 409 if code in CONFLICTS else 400
    if code == "ANOMALY_CONFIRMATION_REQUIRED":
        why = " and ".join(ANOMALY_TEXT[reason] for reason in refused.detail)
        words = (
            f"Check the {METERS[field].lower()} reading: {why}. Correct it, or confirm it below."
        )
    elif code == "UNIT_MISMATCH":
        unit = rule_forms.DISTANCE_LABELS.get(refused.detail, "its earlier unit")
        words = f"This vehicle's odometer readings are in {unit}. Enter the reading in {unit}."
    elif code in INVALID and field in FIELD_ERRORS:
        words = FIELD_ERRORS[field]
    else:
        words = REFUSALS.get(code, REFUSALS["INVALID_REQUEST"])
    return status, words, refused


class _BadTime(Exception):
    pass


def local_input(value):
    """An instant as a date-and-time control shows it, in station time."""
    return station_strftime(value, "%Y-%m-%dT%H:%M")[:16] if value else ""


def instant(post, name, *, stored=None):
    """The posted station time, or None when empty.

    An unchanged one stays the stored instant, as the control has no seconds and cannot tell the
    two hours of a clock change apart.
    """
    value = post.get(name, "").strip()
    if not value:
        return None
    if stored is not None and value == local_input(stored):
        return stored
    try:
        return admin_pages.local_effective_at({"when": "at", "at": value}, _BadTime)
    except _BadTime:
        raise ReadingRefused("INVALID_TIME", name) from None


def amount(post, name):
    try:
        return rule_forms.number(post, name)
    except RuleRefused:
        raise ReadingRefused("INVALID_READING", name) from None


def read_readings(post, kinds=tuple(METERS)):
    """{kind: what record_readings() takes} for every meter that was filled in."""
    readings = {}
    for kind in kinds:
        value = amount(post, kind)
        if value is not None:
            readings[kind] = (value, post.get("odometer_unit", "")) if kind == "odometer" else value
    return readings


def read_work(post, *, stored_at=None, kinds=tuple(METERS)):
    return WorkText(
        kind=post.get("kind", ""),
        performed_at=instant(post, "performed_at", stored=stored_at),
        description=post.get("description", ""),
        performed_by=post.get("performed_by", ""),
        readings=read_readings(post, kinds),
        rule_ids=tuple(post.getlist("rules")),
    )


# What was confirmed is one reading at one time: changing either asks again.


def confirm_token(post, kind, at="performed_at"):
    unit = post.get("odometer_unit", "") if kind == "odometer" else ""
    return "|".join((post.get(kind, "").strip(), unit, post.get(at, "").strip()))


def confirmed(post, at="performed_at"):
    return tuple(
        kind for kind in METERS if post.get(f"confirm_{kind}") == confirm_token(post, kind, at)
    )


def confirmations(post, refused, at="performed_at"):
    """The boxes to show: the reading just refused, and those already confirmed."""
    asked = refused is not None and refused.reason_code == "ANOMALY_CONFIRMATION_REQUIRED"
    done = confirmed(post, at)
    return [
        {
            "kind": kind,
            "label": f"The {label.lower()} reading is right",
            "token": confirm_token(post, kind, at),
            "checked": kind in done,
        }
        for kind, label in METERS.items()
        if kind in done or (asked and refused.field == kind)
    ]


WORK_FIELDS = (
    "kind",
    "performed_at",
    "description",
    "performed_by",
    "odometer",
    "odometer_unit",
    "hours",
    "reason",
)


def posted_values(post):
    return {
        **{name: post.get(name, "") for name in WORK_FIELDS},
        "rules": post.getlist("rules"),
        "replace": [kind for kind in METERS if post.get(f"replace_{kind}") == "1"],
        "taken_at": post.get("taken_at", ""),
    }


def form_values(text):
    """What the form shows for a stored draft or work record."""
    odometer, unit = text.readings.get("odometer", (None, ""))
    return {
        "kind": text.kind,
        "performed_at": local_input(text.performed_at),
        "description": text.description,
        "performed_by": text.performed_by,
        "odometer": rule_forms.plain(odometer),
        "odometer_unit": unit,
        "hours": rule_forms.plain(text.readings.get("hours")),
        "rules": list(text.rule_ids),
        "replace": [],
    }


def missing_readings(versions, kinds):
    """The MWK-5 warning: each rule with a usage part that the work has no reading for."""
    found = []
    for version in versions:
        parts = []
        if version.distance_amount is not None and "odometer" not in kinds:
            parts.append("distance")
        if version.hours_amount is not None and "hours" not in kinds:
            parts.append("engine hours")
        if parts:
            found.append({"name": version.name, "parts": " and ".join(parts)})
    return found
