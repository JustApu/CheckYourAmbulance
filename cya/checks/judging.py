"""How one check of a vehicle's item is judged (SPEC 4.4 MSL-1, MSL-2; 7.10 EXD-1 to EXD-4).

settle() is the one place that decides the outcome from the stated result, the count, the
measurement and the expiration date, for a live check, a paper check, a correction and a
verification. It is pure: the caller gives the item as the check resolved it and the agency's
day of the check. A stated outcome that the values contradict is refused, never changed.

An asset's items have their own kinds and rules in cya.checks.asset_checks (EQC-3).
"""

from datetime import date

from cya.checklists import measurement

DATED, UNREADABLE, NO_UNITS = "DATED", "UNREADABLE", "NO_UNITS"
# Why a check of an item that tracks expiration has no date (EXD-3).
NO_DATE_REASONS = (UNREADABLE, NO_UNITS)


class CheckError(ValueError):
    """A rule was violated; the command rolls back and is audited as failed.

    code is the stable wire code, status the HTTP status it maps to, path a safe schema path.
    """

    def __init__(self, code, message, *, status=422, path=None):
        super().__init__(message)
        self.code, self.status, self.path = code, status, path


def parse_date(value, path):
    """A date from YYYY-MM-DD text; other forms that Python also reads are refused."""
    if value is None:
        return None
    try:
        if not isinstance(value, str):
            raise ValueError
        found = date.fromisoformat(value)
        if found.isoformat() != value:
            raise ValueError
    except ValueError:
        raise CheckError("INVALID_OBSERVATION", "the date must be YYYY-MM-DD", path=path) from None
    return found


def parse_no_date_reason(value):
    if value is not None and value not in NO_DATE_REASONS:
        raise CheckError(
            "INVALID_OBSERVATION",
            f"no_date_reason must be one of {list(NO_DATE_REASONS)}",
            path="no_date_reason",
        )
    return value


def date_reading(shape):
    """What the row keeps about its date: DATED, the reason for none, or None (EXD-3)."""
    return DATED if shape["expiration_date"] is not None else shape["no_date_reason"]


def settle(item, shape, day):
    """Set shape's outcome, derived and no_date_reason for this item, or raise CheckError."""
    fails = date_fails(item, shape, day)
    shape["derived"] = shape["outcome"] is None
    shape["outcome"] = "FAILED" if fails and shape["derived"] else derive_outcome(item, shape)
    check_outcome(item, shape, fails)
    check_observation(item, shape)
    _check_date(item, shape, fails)


def date_fails(item, shape, day):
    """Whether the date alone makes the item Failed: before the day, or not readable (EXD-4)."""
    if not item.requirement.expiration_tracked:
        return False
    found = shape["expiration_date"]
    return shape["no_date_reason"] == UNREADABLE or (found is not None and found < day)


def check_observation(item, shape):
    """Quantity and measurement must match the item kind (SPEC 4.4, contracts Record a check)."""
    requirement, outcome = item.requirement, shape["outcome"]
    quantity, measured = shape["quantity"], shape["measurement"]
    observed = outcome != "UNABLE_TO_INSPECT"  # nothing can be observed when unable to inspect
    if requirement.kind == "VEHICLE_READING":
        raise CheckError(
            "NOT_YET_SUPPORTED",
            "vehicle readings are recorded as odometer entries, not checks",
            path="item_id",
        )
    if requirement.kind == "QUANTITY":
        if measured is not None or (quantity is None) == observed:
            raise CheckError(
                "INVALID_OBSERVATION",
                "a quantity item needs a quantity (and none when unable to inspect)",
                path="quantity",
            )
        if outcome == "PASSED" and quantity != item.effective_quantity:
            raise CheckError(
                "INVALID_OBSERVATION",
                f"a Passed quantity must equal the target of {item.effective_quantity}",
                path="quantity",
            )
    elif requirement.kind == "MEASUREMENT":
        # With no unit there, there is nothing to measure either (EXD-3).
        absent = requirement.expiration_tracked and shape.get("no_date_reason") == NO_UNITS
        if quantity is not None or (measured is None) == (observed and not absent):
            raise CheckError(
                "INVALID_OBSERVATION",
                "a measurement item needs a measurement (and none when unable to inspect)",
                path="measurement",
            )
        if measured is not None:
            _check_measurement(requirement, outcome, *measured)
    elif quantity is not None or measured is not None:
        raise CheckError(
            "INVALID_OBSERVATION",
            "this item kind takes no quantity or measurement",
            path="quantity",
        )


def _check_measurement(requirement, outcome, value, unit):
    rules = requirement.measurement_rules
    if unit != requirement.unit:
        message = f"the measurement unit must be {requirement.unit}"
    elif not measurement.accepts(rules, value):
        # Never rounded to the nearest one (MSL-2).
        message = (
            "the value is not one of the item's choices"
            if "choices" in rules
            else f"the value must be a multiple of {rules['step']}"
        )
    elif outcome == "PASSED" and not measurement.within(rules, value):
        message = (
            f"a Passed value must be {measurement.limits_text(rules, unit)[0].lower()}"
            f"{measurement.limits_text(rules, unit)[1:]}"
        )
    else:
        return
    raise CheckError("INVALID_OBSERVATION", message, path="measurement")


def derive_outcome(item, shape):
    """The outcome to store: the one stated, or the one that the count or the value implies.

    A count is derived against the exact target (SPEC 4.4, SEAL-6): a count equal to the target,
    including an active stocking deviation's alternate quantity, is Passed; any other count is
    Failed. A measurement is derived from the item's limits when it has some (MSL-1). The crew
    member may still state Failed for a matching count or a value within the limits (condition,
    not count), but neither can be stated as Passed when it does not fit (check_observation), so
    the stated outcome can only make the derived one worse.
    """
    if shape["outcome"] is not None:
        return shape["outcome"]
    requirement = item.requirement
    if requirement.kind == "MEASUREMENT" and measurement.has_limits(requirement.measurement_rules):
        if shape["measurement"] is None:
            raise CheckError(
                "INVALID_OBSERVATION", "a measurement item needs a measurement", path="measurement"
            )
        inside = measurement.within(requirement.measurement_rules, shape["measurement"][0])
        return "PASSED" if inside else "FAILED"
    if requirement.kind != "QUANTITY":
        raise CheckError("INVALID_OUTCOME", "the outcome is required for this item", path="outcome")
    if shape["quantity"] is None:
        raise CheckError("INVALID_OBSERVATION", "a quantity item needs a quantity", path="quantity")
    return "PASSED" if shape["quantity"] == item.effective_quantity else "FAILED"


def check_outcome(item, shape, date_failed=False):
    """An expired or unreadable date is Failed even where the item leaves Failed out (EXD-4)."""
    outcome = shape["outcome"]
    if outcome not in item.requirement.allowed_outcomes and not (
        date_failed and outcome == "FAILED"
    ):
        raise CheckError(
            "INVALID_OUTCOME", "the outcome is not allowed for this item", path="outcome"
        )
    if outcome == "UNABLE_TO_INSPECT" and shape["explanation"] is None:
        raise CheckError(
            "EXPLANATION_REQUIRED", "Unable to Inspect requires a reason", path="explanation"
        )


def _check_date(item, shape, date_failed):
    """The date, or why there is none, must fit the item and its result (EXD-1, EXD-3, EXD-4)."""
    found, reason = shape["expiration_date"], shape["no_date_reason"]

    def refuse(message, code="INVALID_OBSERVATION", path="expiration_date"):
        raise CheckError(code, message, path=path)

    if not item.requirement.expiration_tracked:
        if found is not None or reason is not None:
            refuse("this item has no expiration date")
        return
    if found is not None and reason is not None:
        refuse("give the date or why there is none, not both")
    outcome = shape["outcome"]
    if outcome == "UNABLE_TO_INSPECT":
        if found is not None or reason is not None:
            refuse("no date is recorded when unable to inspect")
        return
    if item.requirement.kind == "QUANTITY":
        if shape["quantity"] == 0:
            if found is not None or reason == UNREADABLE:
                refuse("there is no unit to read a date from")
            shape["no_date_reason"] = NO_UNITS  # the count says so
            return
        if reason == NO_UNITS:
            refuse("the count says that there are units", path="no_date_reason")
    elif reason == NO_UNITS and outcome != "FAILED":
        refuse("an item that is not there is Failed", "INVALID_OUTCOME", "outcome")
    if found is None and reason is None:
        refuse(
            "read the expiration date, or say that it is missing or cannot be read",
            "EXPIRATION_DATE_REQUIRED",
        )
    if date_failed and outcome == "PASSED":
        refuse("the item is Failed by its expiration date", "INVALID_OUTCOME", "outcome")
