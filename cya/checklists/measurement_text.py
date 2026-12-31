"""An item's limits, step and choices as people type them: in the item forms and in the vehicle
and kit library files (SPEC 4.4 MSL-1, MSL-2; 4.7 IMP-8; issue #880).

Both use the same text. A limit is a number, which is itself allowed ("500"), or has a sign in
front (">500", "<=2200"). A choice is "label=value". Forms have one choice on each line; CSV
files separate them with "|". JSON files carry the stored form of cya.checklists.measurement.

A file from before these fields existed does not say whether an item has limits, so it never
removes them (IMP-8): its entries have no "measurement_rules" key, and kept_rules() gives the
rules that the item keeps.
"""

import re

from cya.checklists import measurement
from cya.checklists.measurement import MeasurementRuleError

FIELDS = ("lowest", "highest", "step", "choices")
_LIMIT = {
    "lowest": re.compile(r"(>=|>)?\s*([^<>=]*)"),
    "highest": re.compile(r"(<=|<)?\s*([^<>=]*)"),
}
_NAMES = {"lowest": "the lowest value", "highest": "the highest value"}
UNIT_CHANGED = (
    "the item has limits, a step or choices in {old}, and this file changes the unit without "
    "giving new ones; use a current file and state them"
)


def _limit_text(rules, name):
    bound = rules.get(name)
    if bound is None:
        return ""
    sign = "" if bound["inclusive"] else ">" if name == "lowest" else "<"
    return f"{sign}{bound['value']}"


def to_text(rules, separator="|"):
    """{field: text} of the stored rules; every text is empty for an item without them."""
    rules = rules or {}
    return {
        "lowest": _limit_text(rules, "lowest"),
        "highest": _limit_text(rules, "highest"),
        "step": rules.get("step", ""),
        "choices": separator.join(f"{c['label']}={c['value']}" for c in rules.get("choices", ())),
    }


def _limit(text, name):
    match = _LIMIT[name].fullmatch(text)
    if match is None:
        signs = "> or >=" if name == "lowest" else "< or <="
        raise MeasurementRuleError(
            f"{_NAMES[name]} must be a number, with {signs} in front if needed"
        )
    return {"value": match[2].strip(), "inclusive": match[1] not in (">", "<")}


def _choice(text):
    label, sign, value = text.rpartition("=")
    if not sign:
        raise MeasurementRuleError(f"write the choice {text!r} as label=value")
    return {"label": label.strip(), "value": value.strip()}


def from_text(texts, separator="|"):
    """The rules typed in these texts, still to be checked by measurement.clean, or None."""
    texts = {name: (texts.get(name) or "").strip() for name in FIELDS}
    rules = {name: _limit(texts[name], name) for name in ("lowest", "highest") if texts[name]}
    if texts["step"]:
        rules["step"] = texts["step"]
    if texts["choices"]:
        rules["choices"] = [
            _choice(part.strip()) for part in texts["choices"].split(separator) if part.strip()
        ]
    return rules or None


def form_values(rules):
    """The item form's fields for these rules."""
    return {f"measure_{name}": text for name, text in to_text(rules, "\n").items()}


def posted_values(post):
    return {f"measure_{name}": post.get(f"measure_{name}", "") for name in FIELDS}


def posted_rules(post, kind):
    """The rules posted with a measurement item; other kinds have none, as they have no unit."""
    if kind != "MEASUREMENT":
        return None
    return from_text({name: post.get(f"measure_{name}", "") for name in FIELDS}, "\n")


def kept_rules(fields, current):
    """The rules an item keeps when its file does not mention them (IMP-8), or None.

    fields are the entry's checked fields; current is the item's present definition or
    requirement version, or None for a new item.
    """
    if current is None or not current.measurement_rules or fields["kind"] != "MEASUREMENT":
        return None
    if fields["unit"] != current.unit:
        raise MeasurementRuleError(UNIT_CHANGED.format(old=current.unit))
    return measurement.clean(
        current.measurement_rules,
        kind="MEASUREMENT",
        allowed_outcomes=fields["allowed_outcomes"],
    )


def kept_note(label, rules, unit):
    return (
        f"{label}: this file does not mention limits, a step or choices, so the item keeps "
        f"them ({measurement.rules_text(rules, unit)})"
    )
