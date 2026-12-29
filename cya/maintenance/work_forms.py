"""Reading the work and reading forms, and saying in words why one was refused (issue #808)."""

import re
from decimal import Decimal

from cya.core import admin_pages
from cya.maintenance import rule_forms
from cya.maintenance.costs import AMOUNTS, MAX_PARTS, CostRefused, Part, WorkCosts
from cya.maintenance.models import MAX_FILES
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
    "part_description": "Name the part, or empty the whole line.",
    "part_quantity": "Enter the quantity as a number above zero with at most three decimal places.",
    "part_unit_cost": "Enter the cost of one as a number with at most four decimal places.",
    "labor_hours": "Enter the hours of labor as a number with at most three decimal places.",
    "labor_cost": "Enter the cost of labor as a number with at most four decimal places.",
    "other": "Enter other costs as a number with at most four decimal places.",
    "tax": "Enter the tax as a number with at most four decimal places.",
    "total": "Enter the total as a number with at most four decimal places.",
    "invoice": "Enter the invoice number in at most 200 characters.",
}
REFUSALS = {
    "DONE_IN_FUTURE": "The work cannot have been done in the future. Check the date and time.",
    "TAKEN_IN_FUTURE": "The reading cannot be from the future. Check the date and time.",
    "RULE_NOT_FOUND": FIELD_ERRORS["rules"],
    "RULE_ENDED": "One of the chosen rules has ended. Restart it first, or leave it out.",
    "VENDOR_NOT_FOUND": "Choose the vendor again. This one is no longer a service vendor.",
    "VENDOR_INACTIVE": "This vendor is no longer in use. Choose another, or enter who did it.",
    "TWO_PERFORMERS": "Choose a vendor or enter who did it, not both.",
    "TOO_MANY_PARTS": f"A work record holds at most {MAX_PARTS} part lines.",
    "DRAFT_NOT_FOUND": "This draft is no longer available.",
    "DRAFT_CLOSED": "This draft was already posted or cancelled.",
    "STALE_DRAFT": "Someone else changed this draft. Reload the page to see it, then try again.",
    "WORK_NOT_FOUND": "This work record is no longer available.",
    "WORK_VOIDED": "This work record was voided, so it cannot be changed.",
    "CONTRACT_NOT_FOUND": "Choose a contract visible in this module that was in force when the work was done.",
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
    "FILE_LIMIT_REACHED": f"This work can take no more files. It holds up to {MAX_FILES}, with any invoices.",
    "INVOICE_NOT_SAID": "Say whether the file is an invoice, and choose the file again.",
    "FILE_NOT_FOUND": "That file was not found.",
    "FILE_REMOVED": "That file was already removed.",
    "FILE_NOT_REMOVED": "Remove the file before you purge it.",
    "FILE_PURGED": "That file was already purged.",
    "INVALID_FILE": "Choose the file again.",
    "VEHICLE_NOT_FOUND": "This vehicle is no longer available.",
    "ASSET_NOT_FOUND": "This asset is no longer available.",
    "INVALID_REQUEST": "Check the form and try again.",
}
FILE_LABELS = {"JPEG": "Photo", "PDF": "Document"}
CONFLICTS = frozenset(
    {
        "ANOMALY_CONFIRMATION_REQUIRED",
        "DRAFT_CLOSED",
        "FILE_LIMIT_REACHED",
        "FILE_NOT_REMOVED",
        "FILE_PURGED",
        "FILE_REMOVED",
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
INVALID = ("INVALID_WORK", "INVALID_READING", "INVALID_TIME", "INVALID_COST")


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
    elif getattr(refused, "line", None):
        words = f"Part line {refused.line}: {FIELD_ERRORS[refused.name]}"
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
        vendor_id=post.get("vendor") or None,
    )


# Costs. The form has them only for someone who may see them, and then says so with costs_shown:
# without it the command keeps what is there.

PART_FIELDS = ("description", "quantity", "unit_cost")
SPARE_PARTS = 3
AMOUNT = re.compile(r"\d{1,10}(\.\d+)?|\.\d+", re.ASCII)


def _amount(value, field, line=None):
    value = value.strip()
    if re.fullmatch(r"[0-9]{1,3}(,[0-9]{3})+(\.[0-9]+)?", value):
        value = value.replace(",", "")
    if not value:
        return None
    if not AMOUNT.fullmatch(value):
        raise CostRefused("INVALID_COST", field, line)
    return Decimal(value)


def _part_rows(post):
    columns = [post.getlist(f"part_{name}") for name in PART_FIELDS]
    if len({len(column) for column in columns}) != 1:
        raise CostRefused("INVALID_REQUEST")
    return list(zip(*columns, strict=True))


def read_costs(post):
    if post.get("costs_shown") != "1":
        return None
    return WorkCosts(
        parts=tuple(
            Part(
                description.strip(),
                _amount(quantity, "part_quantity", line),
                _amount(unit_cost, "part_unit_cost", line),
            )
            for line, (description, quantity, unit_cost) in enumerate(_part_rows(post), 1)
        ),
        labor_hours=_amount(post.get("labor_hours", ""), "labor_hours"),
        invoice=post.get("invoice", ""),
        **{name: _amount(post.get(name, ""), name) for name in AMOUNTS},
    )


def _cost_form(parts, values, *, spare):
    rows = [dict(zip(PART_FIELDS, part, strict=True)) for part in parts]
    rows += [dict.fromkeys(PART_FIELDS, "")] * spare
    return {"parts": rows[: MAX_PARTS + SPARE_PARTS], **values}


def cost_values(costs):
    """What the form shows for stored costs."""
    plain = rule_forms.plain
    return _cost_form(
        [(part.description, plain(part.quantity), plain(part.unit_cost)) for part in costs.parts],
        {
            "labor_hours": plain(costs.labor_hours),
            "invoice": costs.invoice,
            **{name: plain(getattr(costs, name)) for name in AMOUNTS},
        },
        spare=SPARE_PARTS,
    )


def posted_costs(post):
    try:
        parts = _part_rows(post)
    except CostRefused:
        parts = []
    names = ("labor_hours", "invoice", *AMOUNTS)
    return _cost_form(
        parts,
        {name: post.get(name, "") for name in names},
        spare=SPARE_PARTS if post.get("do") == "parts" or not parts else 0,
    )


def money(value):
    """An amount with its cents, and with more places only when it has them."""
    places = max(2, -value.normalize().as_tuple().exponent)
    return f"{value:,.{places}f}"


def costs_shown(costs):
    """The costs of a record as a page shows them; None when none were entered."""
    if not costs:
        return None

    def known(value):
        return "Unknown" if value is None else money(value)

    lines, difference = costs.lines_total, costs.difference
    return {
        "parts": [
            {
                "description": part.description,
                "quantity": rule_forms.plain(part.quantity) or "Unknown",
                "unit_cost": known(part.unit_cost),
                "amount": known(part.amount),
            }
            for part in costs.parts
        ],
        "labor_hours": rule_forms.plain(costs.labor_hours) or "Unknown",
        "labor_cost": known(costs.labor_cost),
        "other": known(costs.other),
        "tax": known(costs.tax),
        "total": known(costs.total),
        "invoice": costs.invoice,
        "lines": None if lines is None else money(lines),
        "incomplete": costs.incomplete,
        "difference": money(abs(difference)) if difference else None,
        "more": bool(difference) and difference > 0,
    }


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
    "vendor",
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
        "vendor": text.vendor_id or "",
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
