"""Read the create-contract form without making posted module or permission choices trusted."""

from datetime import date
from decimal import Decimal, InvalidOperation

from cya.maintenance.contracts import KEEP, ContractRefused, ContractText, CoverChange, TermChange

KINDS = (("WARRANTY", "Warranty"), ("SERVICE", "Service contract"))


def _date(post, name, *, optional=False):
    value = post.get(name, "").strip()
    if optional and not value:
        return None
    if len(value) != 10:
        raise ContractRefused("INVALID_CONTRACT", name)
    try:
        found = date.fromisoformat(value)
    except ValueError:
        raise ContractRefused("INVALID_CONTRACT", name) from None
    if found.isoformat() != value:
        raise ContractRefused("INVALID_CONTRACT", name)
    return found


def create_values(post, *, cover_kinds, costs_allowed):
    """Return the command values for the scopes this page has independently authorized."""
    kind = post.get("kind", "")
    if kind not in dict(KINDS):
        raise ContractRefused("INVALID_CONTRACT", "kind")

    known_fields = {"kind", "name", "number", "vendor", "start_on", "end_on", "cost"}
    for one in ("vehicle", "asset"):
        known_fields.update({f"{one}_id", f"{one}_coverage"})
    for key in post.keys():
        if key not in known_fields and key not in {"csrfmiddlewaretoken", "operation_id"}:
            raise ContractRefused("INVALID_CONTRACT", "form")
    for one in {"vehicle", "asset"} - set(cover_kinds):
        if post.getlist(f"{one}_id") or post.get(f"{one}_coverage", ""):
            raise ContractRefused("INVALID_CONTRACT", one)
    if not costs_allowed and post.get("cost", "").strip():
        raise ContractRefused("INVALID_COST", "cost")

    end_on = _date(post, "end_on", optional=True)
    cost = KEEP
    if costs_allowed:
        raw_cost = post.get("cost", "").strip()
        if raw_cost:
            try:
                cost = Decimal(raw_cost)
            except InvalidOperation:
                raise ContractRefused("INVALID_COST", "cost") from None
        else:
            cost = None

    text = ContractText(
        kind=kind,
        name=post.get("name", ""),
        vendor_id=post.get("vendor", ""),
        number=post.get("number", ""),
    )
    term = TermChange(
        start_on=_date(post, "start_on"),
        end_on=end_on,
        cost=cost,
    )
    cover = tuple(
        CoverChange(
            kind=one,
            add=tuple(post.getlist(f"{one}_id")),
            text=post.get(f"{one}_coverage", ""),
        )
        for one in ("vehicle", "asset")
        if one in cover_kinds
    )
    if not cover:
        raise ContractRefused("INVALID_CONTRACT", "subjects")
    return text, (term,), cover


def basic_values(post):
    """Read fields that MCO-6 shows as shared across the modules."""
    kind = post.get("kind", "")
    if kind not in dict(KINDS):
        raise ContractRefused("INVALID_CONTRACT", "kind")
    return ContractText(
        kind=kind,
        name=post.get("name", ""),
        vendor_id=post.get("vendor", ""),
        number=post.get("number", ""),
    )


def renewal_values(post, *, costs_allowed):
    """A renewal is one new term. Keep its cost untouched when this view withholds it."""
    cost = KEEP
    if costs_allowed:
        raw_cost = post.get("cost", "").strip()
        if raw_cost:
            try:
                cost = Decimal(raw_cost)
            except InvalidOperation:
                raise ContractRefused("INVALID_COST", "cost") from None
        else:
            cost = None
    elif post.get("cost", "").strip():
        raise ContractRefused("INVALID_COST", "cost")
    return TermChange(
        start_on=_date(post, "start_on"), end_on=_date(post, "end_on", optional=True), cost=cost
    )


def term_values(post, *, costs_allowed, number=None, revision=0, cost_revision=0, removed=False):
    """Read one term update without erasing a cost withheld by the projection."""
    cost = KEEP
    if costs_allowed:
        raw_cost = post.get("cost", "").strip()
        if raw_cost:
            try:
                cost = Decimal(raw_cost)
            except InvalidOperation:
                raise ContractRefused("INVALID_COST", "cost") from None
        else:
            cost = None
    elif post.get("cost", "").strip():
        raise ContractRefused("INVALID_COST", "cost")
    return TermChange(
        number=number,
        revision=revision,
        start_on=_date(post, "start_on"),
        end_on=_date(post, "end_on", optional=True),
        removed=removed,
        cost=cost,
        cost_revision=cost_revision,
    )


def coverage_values(post, *, kind, baseline_ids, text_revision):
    """Build an add/remove delta from the displayed baseline for this module only."""
    selected = tuple(dict.fromkeys(post.getlist("subjects")))
    current = set(baseline_ids)
    wanted = set(selected)
    return CoverChange(
        kind=kind,
        add=tuple(sorted(wanted - current)),
        remove=tuple(sorted(current - wanted)),
        text=post.get("coverage", ""),
        text_revision=text_revision,
    )
