"""Reading the maintenance forms, and saying in words what a rule says and is due for."""

import re
from datetime import date
from decimal import Decimal, InvalidOperation

from cya.maintenance.rules import RuleRefused, RuleText, Start

DISTANCE_LABELS = {"mi": "miles", "km": "kilometers"}
UNIT_LABELS = {"mi": "mi", "km": "km", "engine_hours": "engine hours"}
TIME_LABELS = (("days", "Days"), ("weeks", "Weeks"), ("months", "Months"), ("years", "Years"))
STATE_LABELS = {
    "overdue": ("Overdue", "bad"),
    "due_soon": ("Due soon", "wait"),
    "unknown": ("Unknown", "info"),
    "not_due": ("Not due", "neutral"),
    "ended": ("Ended", "neutral"),
}
# MDUE-4: which reading is missing or does not fit, and what to enter.
UNKNOWN_TEXT = {
    "no_effective_reading": "The vehicle has no {meter} reading. Record one.",
    "starting_reading_missing": (
        "The {meter} reading at the starting point is not known. Change the rule and enter it."
    ),
    "completion_reading_missing": (
        "The {meter} reading when the work was last done is not known. Add it to that work."
    ),
    "unit_mismatch": (
        "The vehicle's readings are in another unit than the rule. "
        "Change the rule to the vehicle's unit."
    ),
    "reading_below_anchor": (
        "The latest {meter} reading is lower than the one the rule counts from, as after a "
        "replaced meter. Check the reading, or change the rule's starting point."
    ),
}
FIELD_ERRORS = {
    "name": "Enter a name of at most 120 characters.",
    "instructions": "The instructions are too long.",
    "time_amount": "Enter a whole number for the time interval, at most 100 years.",
    "time_unit": "Choose days, weeks, months or years.",
    "time_margin_days": "Enter the warning in whole days, with a time interval.",
    "distance_amount": "Enter a distance above zero with at most one decimal place.",
    "distance_unit": "Choose miles or kilometers.",
    "distance_margin": "Enter the warning distance with at most one decimal place.",
    "hours_amount": "Enter engine hours above zero with at most one decimal place.",
    "hours_margin": "Enter the warning engine hours with at most one decimal place.",
    "fixed_calendar": "Planned dates need a time interval.",
    "start_on": "Enter the date the rule counts from.",
    "start_odometer": "Enter the odometer reading only for a rule with a distance, at most one decimal.",
    "start_hours": "Enter engine hours only for a rule with engine hours, at most one decimal.",
    "reason": "Enter a reason.",
    "margin_mi": "Enter the warning in miles with at most one decimal place.",
    "margin_km": "Enter the warning in kilometers with at most one decimal place.",
    "margin_hours": "Enter the warning in engine hours with at most one decimal place.",
}
REFUSALS = {
    "INVALID_RULE": "Check the form and try again.",
    "NO_INTERVAL": "Enter at least one interval: a time, a distance or engine hours.",
    "MARGIN_TOO_LONG": "The warning must be shorter than its interval.",
    "TIME_ONLY": "Equipment rules have a time interval only.",
    "VEHICLE_UNIT": "The vehicle's readings are in another unit. Enter the distance in that unit.",
    "READING_IN_FUTURE": "A reading cannot be from a day that has not come yet.",
    "VEHICLE_NOT_FOUND": "This vehicle is no longer available.",
    "ASSET_NOT_FOUND": "This asset is no longer available.",
    "NO_CHANGE": "Nothing is different from what is saved.",
    "STALE_RULE": "Someone else changed this rule. Reload the page to see it, then try again.",
    "STALE_TEMPLATE": "Someone else changed this template. Reload the page, then try again.",
    "STALE_MARGINS": "Someone else changed the warnings. Reload the page, then try again.",
    "RULE_ENDED": "This rule has ended. Restart it to change it.",
    "RULE_ACTIVE": "This rule is already active.",
    "TEMPLATE_INACTIVE": "This template is no longer in use.",
    "TARGET_COUNT": "Choose from 1 to 100.",
    "TARGETS_REFUSED": "No rule was added. Correct those marked below.",
}
CONFLICTS = frozenset(
    {
        "NO_CHANGE",
        "STALE_RULE",
        "STALE_TEMPLATE",
        "STALE_MARGINS",
        "RULE_ENDED",
        "RULE_ACTIVE",
        "TEMPLATE_INACTIVE",
    }
)
NUMBER = re.compile(r"\d{1,8}(\.\d+)?")


def refusal_text(code, field=None):
    if field in FIELD_ERRORS and code == "INVALID_RULE":
        return FIELD_ERRORS[field]
    return REFUSALS.get(code, REFUSALS["INVALID_RULE"])


def whole(post, name):
    value = post.get(name, "").strip()
    if not value:
        return None
    if not re.fullmatch(r"[0-9]{1,6}", value):
        raise RuleRefused("INVALID_RULE", name)
    return int(value)


def number(post, name, field=None):
    # A thousands separator is a common way to type a reading; "1,5" is not one.
    value = post.get(name, "").strip()
    if re.fullmatch(r"[0-9]{1,3}(,[0-9]{3})+(\.[0-9]+)?", value):
        value = value.replace(",", "")
    if not value:
        return None
    if not (value.isascii() and NUMBER.fullmatch(value)):
        raise RuleRefused("INVALID_RULE", field or name)
    try:
        return Decimal(value)
    except InvalidOperation:
        raise RuleRefused("INVALID_RULE", field or name) from None


def day(post, name, field="start_on"):
    value = post.get(name, "").strip()
    try:
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise RuleRefused("INVALID_RULE", field) from None


def read_text(post):
    """The posted rule text. A unit counts only with its amount, as its choice is always sent."""
    amount, distance = whole(post, "time_amount"), number(post, "distance_amount")
    return RuleText(
        name=post.get("name", ""),
        instructions=post.get("instructions", ""),
        time_amount=amount,
        time_unit=None if amount is None else post.get("time_unit", ""),
        time_margin_days=whole(post, "time_margin_days"),
        distance_amount=distance,
        distance_unit=None if distance is None else post.get("distance_unit", ""),
        distance_margin=number(post, "distance_margin"),
        hours_amount=number(post, "hours_amount"),
        hours_margin=number(post, "hours_margin"),
        fixed_calendar=post.get("fixed_calendar") == "1",
    )


def read_start(post, suffix=""):
    return Start(
        on=day(post, f"start_on{suffix}"),
        odometer=number(post, f"start_odometer{suffix}", "start_odometer"),
        hours=number(post, f"start_hours{suffix}", "start_hours"),
    )


def plain(value):
    """A number as a person types it: 5000, not 5000.0."""
    if value is None:
        return ""
    return f"{value.normalize():f}" if isinstance(value, Decimal) else str(value)


def form_values(text=None, start=None):
    """What the form shows for a stored rule or template."""
    values = {}
    if text is not None:
        for name in RuleText.__dataclass_fields__:
            value = getattr(text, name)
            values[name] = value if isinstance(value, bool) else plain(value)
    if start is not None:
        values.update(
            start_on=start.on.isoformat(),
            start_odometer=plain(start.odometer),
            start_hours=plain(start.hours),
        )
    return values


def posted_values(post):
    """What the person typed, shown again after a refusal."""
    names = (*RuleText.__dataclass_fields__, "start_on", "start_odometer", "start_hours", "reason")
    values = {name: post.get(name, "") for name in names}
    values["fixed_calendar"] = post.get("fixed_calendar") == "1"
    return values


def amount_text(value, unit):
    return f"{value.normalize():,f} {UNIT_LABELS[unit]}"


def interval_text(text):
    """ "Every 6 months or 5,000 mi, whichever comes first" (MRL-2)."""
    parts = []
    if text.time_amount is not None:
        one = text.time_amount == 1
        parts.append(text.time_unit[:-1] if one else f"{text.time_amount} {text.time_unit}")
    if text.distance_amount is not None:
        parts.append(amount_text(text.distance_amount, text.distance_unit))
    if text.hours_amount is not None:
        parts.append(amount_text(text.hours_amount, "engine_hours"))
    if len(parts) == 1:
        return f"Every {parts[0]}"
    return f"Every {', '.join(parts[:-1])} or {parts[-1]}, whichever comes first"


def detail_text(text):
    """What a rule says besides its interval: its own warnings and planned dates."""
    warnings = []
    if text.time_margin_days is not None:
        days = text.time_margin_days
        warnings.append(f"{days} day{'' if days == 1 else 's'}")
    if text.distance_margin is not None:
        warnings.append(amount_text(text.distance_margin, text.distance_unit))
    if text.hours_margin is not None:
        warnings.append(amount_text(text.hours_margin, "engine_hours"))
    details = [f"Own warning: {', '.join(warnings)} before."] if warnings else []
    if text.fixed_calendar:
        details.append("Kept to planned dates.")
    return " ".join(details)


def part_rows(result):
    """Each part of a rule for the page: its state, what it is due at, and the reading used."""
    rows = []
    order = list(STATE_LABELS)
    # The part that decides comes first (MDUE-2).
    for part in sorted(result.parts, key=lambda part: order.index(part.state)):
        label, tone = STATE_LABELS[part.state]
        row = {"label": label, "tone": tone, "due_on": part.due_on, "reading_on": part.reading_on}
        if part.kind == "usage":
            meter = "engine-hours" if part.unit == "engine_hours" else "odometer"
            if part.due_value is not None:
                row["due_at"] = amount_text(part.due_value, part.unit)
            if part.current_value is not None and part.unknown_reason != "unit_mismatch":
                row["reading"] = amount_text(part.current_value, part.unit)
            if part.unknown_reason:
                row["unknown"] = UNKNOWN_TEXT[part.unknown_reason].format(meter=meter)
        rows.append(row)
    return rows
