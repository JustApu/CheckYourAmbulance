"""The list of assets with the state of their checks (SPEC EQC-16, issue #842).

A state is calculated, so a filter by it needs the state of every asset that the other filters
leave. Without that filter only the page's own assets are calculated.
"""

from urllib.parse import urlencode

from cya.equipment_maintenance.asset_states import LABELS, asset_states
from cya.maintenance import assets

FILTERS = ("state", "place", "category")
NOT_LISTED = "Not in the list"


def _choices(names, chosen):
    """The names in order, with the chosen one also when no asset has it now."""
    return [
        (name, name if name in names else NOT_LISTED)
        for name in sorted(
            {*names, *([chosen] if chosen else [])}, key=lambda name: name.casefold()
        )
    ]


def listing(user, query, now, *, offset, size):
    """What the page shows. A place that the person may not see has no name here (EQA-4).

    A filter that nothing matches, also one that is in no list, gives an empty result.
    """
    organization_id = str(user.organization_id)
    chosen = {name: query.get(name, "")[:200] for name in FILTERS}
    subjects = assets.asset_subjects(organization_id)
    records = assets.asset_contexts(user, [subject.pk for subject in subjects])
    places = {record.place_label for record in records.values()}
    categories = {record.category for record in records.values() if record.category}
    found = [
        subject
        for subject in subjects
        if (record := records.get(subject.pk))
        and chosen["place"] in ("", record.place_label)
        and chosen["category"] in ("", record.category)
    ]
    states = {}
    if chosen["state"]:
        states = asset_states(organization_id, found, now)
        found = [subject for subject in found if chosen["state"] in states[subject.pk].states]
    total = len(found)
    # An offset past the end gives the last page, so that no link leads outside the list.
    offset = min(offset, max(0, total - 1) // size * size)
    page = found[offset : offset + size]
    if not chosen["state"]:
        states = asset_states(organization_id, page, now)
    state_choices = list(LABELS.items())
    if chosen["state"] and chosen["state"] not in LABELS:
        state_choices.append((chosen["state"], NOT_LISTED))
    kept = {name: value for name, value in chosen.items() if value}
    return {
        "rows": [{"record": records[subject.pk], "checks": states[subject.pk]} for subject in page],
        "total": total,
        "any_asset": bool(subjects),
        "filtered": bool(kept),
        "filter_query": urlencode(kept),
        "filters": (
            ("state", "Checks", "Any state", chosen["state"], state_choices),
            ("place", "Place", "All places", chosen["place"], _choices(places, chosen["place"])),
            (
                "category",
                "Category",
                "All categories",
                chosen["category"],
                _choices(categories, chosen["category"]),
            ),
        ),
        "offset": offset,
        "first": offset + 1,
        "last": offset + len(page),
        "previous_offset": max(0, offset - size),
        "next_offset": offset + size if offset + size < total else None,
    }
