"""Measurement limits, steps and choices of an item (SPEC 4.4 MSL-1 to MSL-3, issue #880).

One item version keeps them together as `measurement_rules`, in this form (absent parts are left
out, and an item with none of them has null):

    {"lowest": {"value": "500", "inclusive": true},
     "highest": {"value": "2200", "inclusive": true},
     "step": "50",
     "choices": [{"label": "Empty", "value": "0"}, ...]}

Numbers are decimal text, never floating point, so a value equal to a limit is judged exactly.
Pure functions: nothing here reads the database.
"""

from decimal import Decimal, InvalidOperation, localcontext

KEYS = frozenset({"lowest", "highest", "step", "choices"})
MAX_CHOICES = 50
MAX_CHOICE_LABEL = 40
PLACES = 10
LIMIT = Decimal(10) ** 19
# Enough digits for any quotient of two accepted numbers, so no step test is ever rounded.
_PRECISION = 80


class MeasurementRuleError(ValueError):
    """The limits, step or choices are not usable; the message says why."""


def plain(number):
    """Decimal text without an exponent or trailing zeros: 0.50 is 0.5 and 5E+2 is 500."""
    text = format(number, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("", "-0") else text


def _number(value, where):
    if type(value) is int:
        value = str(value)
    try:
        number = Decimal(value) if isinstance(value, str) else None
    except InvalidOperation:
        number = None
    if number is None or not number.is_finite():
        raise MeasurementRuleError(f"{where} must be a decimal number written as text")
    if abs(number) >= LIMIT or -number.as_tuple().exponent > PLACES:
        raise MeasurementRuleError(
            f"{where} must have at most 19 digits before and {PLACES} after the decimal point"
        )
    return number


def _bound(value, where):
    if not isinstance(value, dict) or set(value) != {"value", "inclusive"}:
        raise MeasurementRuleError(f"{where} needs a value and whether it is included")
    if type(value["inclusive"]) is not bool:
        raise MeasurementRuleError(f"{where}: inclusive must be true or false")
    return {"value": plain(_number(value["value"], where)), "inclusive": value["inclusive"]}


def _choices(value):
    if not isinstance(value, list) or not 2 <= len(value) <= MAX_CHOICES:
        raise MeasurementRuleError(f"give 2 to {MAX_CHOICES} choices, or none")
    choices, labels, numbers = [], set(), set()
    for index, choice in enumerate(value, start=1):
        where = f"choice {index}"
        if not isinstance(choice, dict) or set(choice) != {"label", "value"}:
            raise MeasurementRuleError(f"{where} needs a label and a value")
        label = choice["label"].strip() if isinstance(choice["label"], str) else ""
        if not label or len(label) > MAX_CHOICE_LABEL:
            raise MeasurementRuleError(f"{where} needs a label of 1-{MAX_CHOICE_LABEL} characters")
        if "|" in label or not label.isprintable():
            raise MeasurementRuleError(f"{where}: a label is one line of text without |")
        number = _number(choice["value"], where)
        if label.casefold() in labels:
            raise MeasurementRuleError(f"{where} repeats the label {label!r}")
        if number in numbers:
            raise MeasurementRuleError(f"{where} repeats the value {plain(number)}")
        labels.add(label.casefold())
        numbers.add(number)
        choices.append({"label": label, "value": plain(number)})
    return choices


def _on_step(number, step):
    with localcontext() as context:
        context.prec = _PRECISION
        return number % step == 0


def _some_step_is_within(rules):
    """Whether any multiple of the step lies within both limits."""
    if "lowest" not in rules or "highest" not in rules:
        return True
    step, low = Decimal(rules["step"]), Decimal(rules["lowest"]["value"])
    with localcontext() as context:
        context.prec = _PRECISION
        first = (low / step).to_integral_value(rounding="ROUND_CEILING") * step
        return within(rules, first) or within(rules, first + step)


def clean(value, *, kind, allowed_outcomes):
    """The stored form of an item's limits, step and choices, or None when it has none."""
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - KEYS:
        raise MeasurementRuleError(f"measurement_rules takes only {sorted(KEYS)}")
    given = {key: part for key, part in value.items() if part is not None and part != []}
    if not given:
        return None
    if kind != "MEASUREMENT":
        raise MeasurementRuleError(f"{kind} items must not carry limits, a step or choices")
    if "step" in given and "choices" in given:
        raise MeasurementRuleError("give either a step or a list of choices, not both")
    rules = {}
    if "lowest" in given:
        rules["lowest"] = _bound(given["lowest"], "the lowest value")
    if "highest" in given:
        rules["highest"] = _bound(given["highest"], "the highest value")
    if "step" in given:
        step = _number(given["step"], "the step")
        if step <= 0:
            raise MeasurementRuleError("the step must be more than 0")
        rules["step"] = plain(step)
    if "choices" in given:
        rules["choices"] = _choices(given["choices"])
    if "lowest" in rules and "highest" in rules:
        low, high = Decimal(rules["lowest"]["value"]), Decimal(rules["highest"]["value"])
        both = rules["lowest"]["inclusive"] and rules["highest"]["inclusive"]
        if low > high or (low == high and not both):
            raise MeasurementRuleError("the lowest value must be below the highest value")
    if has_limits(rules):
        if "FAILED" not in allowed_outcomes:
            raise MeasurementRuleError("an item with limits must allow the outcome FAILED")
        reachable = (
            any(within(rules, Decimal(choice["value"])) for choice in rules["choices"])
            if "choices" in rules
            else "step" not in rules or _some_step_is_within(rules)
        )
        if not reachable:
            raise MeasurementRuleError("no value that can be entered is within the limits")
    return rules


def has_limits(rules):
    return bool(rules) and ("lowest" in rules or "highest" in rules)


def accepts(rules, number):
    """Whether the value can be entered at all: on the step, or in the list (MSL-2)."""
    if not rules:
        return True
    if "step" in rules:
        return _on_step(number, Decimal(rules["step"]))
    if "choices" in rules:
        return any(Decimal(choice["value"]) == number for choice in rules["choices"])
    return True


def within(rules, number):
    """Whether the value is within the limits (MSL-1); an item without limits has no outside."""
    if not rules:
        return True
    low, high = rules.get("lowest"), rules.get("highest")
    if low is not None:
        bound = Decimal(low["value"])
        if number < bound or (number == bound and not low["inclusive"]):
            return False
    if high is not None:
        bound = Decimal(high["value"])
        if number > bound or (number == bound and not high["inclusive"]):
            return False
    return True


def choice_label(rules, number):
    """The label of the choice with this value, or None (MSL-3)."""
    if not rules or number is None:
        return None
    return next(
        (c["label"] for c in rules.get("choices", ()) if Decimal(c["value"]) == number), None
    )


def value_text(rules, number, unit):
    """A recorded value as people read it: "1/2 (0.5 tanks)" or "450 psi" (MSL-3)."""
    if number is None:
        return ""
    text = f"{plain(Decimal(number))} {unit or ''}".strip()
    label = choice_label(rules, Decimal(number))
    return f"{label} ({text})" if label else text


def limits_text(rules, unit):
    """ "At least 500 and at most 2200 psi", or an empty text without limits."""
    if not has_limits(rules):
        return ""
    parts = []
    if "lowest" in rules:
        words = "at least" if rules["lowest"]["inclusive"] else "more than"
        parts.append(f"{words} {rules['lowest']['value']}")
    if "highest" in rules:
        words = "at most" if rules["highest"]["inclusive"] else "less than"
        parts.append(f"{words} {rules['highest']['value']}")
    text = f"{' and '.join(parts)} {unit or ''}".strip()
    return text[0].upper() + text[1:]


def rules_text(rules, unit):
    """The limits with the step or the choices, for lists, previews and printed forms."""
    if not rules:
        return ""
    parts = [limits_text(rules, unit)] if has_limits(rules) else []
    if "step" in rules:
        parts.append(f"Steps of {rules['step']} {unit or ''}".strip())
    if "choices" in rules:
        parts.append(
            "Choices: " + ", ".join(f"{c['label']} ({c['value']})" for c in rules["choices"])
        )
    return ". ".join(parts)
