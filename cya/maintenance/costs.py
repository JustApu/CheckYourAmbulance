"""What maintenance work cost (SPEC 19.0.0 MCS-1 to MCS-3, issue #809).

Every amount and the invoice number are lines of a work version, apart from its text, so nothing
that reads the text can show them. An amount that was not entered is unknown, never zero. Parts are
text: they take nothing from stock and are no purchase (MNT-13).
"""

from dataclasses import dataclass, replace
from decimal import Decimal

from cya.core.audit_commands import CommandRefused
from cya.core.evidence import MAX_TEXT
from cya.maintenance.models import (
    COST_LIMIT,
    COST_PLACES,
    MAX_PERFORMER,
    QUANTITY_LIMIT,
    QUANTITY_PLACES,
    MaintenanceWorkLine,
)
from cya.maintenance.rules import RuleRefused, _text

GROUP = "costs"
MAX_PARTS = 100
MAX_INVOICE = MAX_PERFORMER
AMOUNTS = ("labor_cost", "other", "tax", "total")


class CostRefused(CommandRefused):
    """A refusal a page can place: the field, and for a part the number of its line."""

    def __init__(self, reason_code, field=None, line=None):
        super().__init__(reason_code)
        self.name, self.line = field, line
        self.field = field if line is None else f"{field}_{line}"


@dataclass(frozen=True)
class Part:
    description: str = ""
    quantity: Decimal | None = None
    unit_cost: Decimal | None = None

    @property
    def amount(self):
        if self.quantity is None or self.unit_cost is None:
            return None
        return self.quantity * self.unit_cost


@dataclass(frozen=True)
class WorkCosts:
    parts: tuple[Part, ...] = ()
    labor_hours: Decimal | None = None
    labor_cost: Decimal | None = None
    other: Decimal | None = None
    tax: Decimal | None = None
    total: Decimal | None = None
    invoice: str = ""

    def __bool__(self):
        return self != NOTHING

    @property
    def lines_total(self):
        """What the entered lines add up to; None without lines, or when one has no amount."""
        amounts = [part.amount for part in self.parts]
        if self.labor_hours is not None or self.labor_cost is not None:
            amounts.append(self.labor_cost)
        amounts += [amount for amount in (self.other, self.tax) if amount is not None]
        return None if not amounts or None in amounts else sum(amounts, Decimal(0))

    @property
    def incomplete(self):
        """Whether a line was entered without what its amount needs."""
        return any(part.amount is None for part in self.parts) or (
            self.labor_hours is not None and self.labor_cost is None
        )

    @property
    def difference(self):
        """The entered total less what the lines add up to, when both are known (MCS-1)."""
        lines = self.lines_total
        return None if lines is None or self.total is None else self.total - lines


NOTHING = WorkCosts()


def _number(value, field, places, limit, *, line=None, zero=True):
    if value is None:
        return None
    if (
        not isinstance(value, Decimal)
        or not value.is_finite()
        or value < 0
        or (value == 0 and not zero)
        or value >= limit
        or value != round(value, places)
    ):
        raise CostRefused("INVALID_COST", field, line)
    # One form for one number, so a repeated request is the same request.
    return Decimal(f"{value.normalize():f}") if value else Decimal(0)


def _words(value, field, limit, *, required=False, line=None):
    try:
        return _text(value, field, limit, required=required)
    except RuleRefused:
        raise CostRefused("INVALID_COST", field, line) from None


def clean_costs(costs):
    """The costs as they are stored. A part line that was left empty is left out."""
    if not isinstance(costs, WorkCosts) or not isinstance(costs.parts, tuple):
        raise CostRefused("INVALID_COST")
    parts = []
    for line, part in enumerate(costs.parts, 1):
        if not isinstance(part, Part):
            raise CostRefused("INVALID_COST")
        if part.quantity is None and part.unit_cost is None and part.description == "":
            continue
        parts.append(
            Part(
                _words(part.description, "part_description", MAX_TEXT, required=True, line=line),
                _number(
                    part.quantity,
                    "part_quantity",
                    QUANTITY_PLACES,
                    QUANTITY_LIMIT,
                    line=line,
                    zero=False,
                ),
                _number(part.unit_cost, "part_unit_cost", COST_PLACES, COST_LIMIT, line=line),
            )
        )
    if len(parts) > MAX_PARTS:
        raise CostRefused("TOO_MANY_PARTS")
    return replace(
        costs,
        parts=tuple(parts),
        labor_hours=_number(costs.labor_hours, "labor_hours", QUANTITY_PLACES, QUANTITY_LIMIT),
        invoice=_words(costs.invoice, "invoice", MAX_INVOICE),
        **{name: _number(getattr(costs, name), name, COST_PLACES, COST_LIMIT) for name in AMOUNTS},
    )


def as_json(costs):
    """Plain values: for a draft's row and for telling one request from another."""

    def plain(value):
        return None if value is None else str(value)

    return {
        "parts": [
            [part.description, plain(part.quantity), plain(part.unit_cost)] for part in costs.parts
        ],
        "labor_hours": plain(costs.labor_hours),
        **{name: plain(getattr(costs, name)) for name in AMOUNTS},
        "invoice": costs.invoice,
    }


def from_json(values):
    """What as_json() gave; an empty object is a draft without costs."""
    if not values:
        return NOTHING

    def number(value):
        return None if value is None else Decimal(value)

    return WorkCosts(
        parts=tuple(
            Part(description, number(quantity), number(unit_cost))
            for description, quantity, unit_cost in values["parts"]
        ),
        labor_hours=number(values["labor_hours"]),
        invoice=values["invoice"],
        **{name: number(values[name]) for name in AMOUNTS},
    )


def write_lines(version, costs):
    """The lines of a new work version, in the order a page shows them."""
    rows = [
        {
            "kind": "PART",
            "description": part.description,
            "quantity": part.quantity,
            "unit_cost": part.unit_cost,
        }
        for part in costs.parts
    ]
    if costs.labor_hours is not None or costs.labor_cost is not None:
        rows.append({"kind": "LABOR", "quantity": costs.labor_hours, "amount": costs.labor_cost})
    for name in ("other", "tax", "total"):
        if getattr(costs, name) is not None:
            rows.append({"kind": name.upper(), "amount": getattr(costs, name)})
    if costs.invoice:
        rows.append({"kind": "INVOICE", "description": costs.invoice})
    for position, row in enumerate(rows, 1):
        MaintenanceWorkLine.objects.create(
            organization_id=version.organization_id, version=version, position=position, **row
        )


def costs_of(organization_id, version_ids):
    """{version id: its WorkCosts}. A page asks only for someone who may see costs (MCS-2)."""
    found = {str(version_id): NOTHING for version_id in version_ids}
    lines = MaintenanceWorkLine.objects.filter(
        organization_id=organization_id, version_id__in=found
    ).order_by("position")
    for line in lines:
        key = str(line.version_id)
        costs = found[key]
        if line.kind == "PART":
            part = Part(line.description, line.quantity, line.unit_cost)
            found[key] = replace(costs, parts=(*costs.parts, part))
        elif line.kind == "LABOR":
            found[key] = replace(costs, labor_hours=line.quantity, labor_cost=line.amount)
        elif line.kind == "INVOICE":
            found[key] = replace(costs, invoice=line.description)
        else:
            found[key] = replace(costs, **{line.kind.lower(): line.amount})
    return found
