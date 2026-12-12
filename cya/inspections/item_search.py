"""Finding an item on a vehicle (SPEC 15.4.0 §4.9 LOC-1 to LOC-5; issue #203 part B).

A crew member types an item's name and sees where it is kept on one vehicle. The search reads the
vehicle's layout at the moment of the search and nothing else (LOC-2): the rows of the vehicle's
current checklist, as `vehicle_label_rows(..., layout_only=True)` gives them, which are each item
requirement in force at the place its current version holds (Not placed included) and each kit
instance assigned to the vehicle with the items of its kit definition version in force. A row the
checklist keeps only for an open one-off order, for an item or kit no longer there, is not read.
A kit's presence line is not an item kept anywhere, so it is left out. The search reads only and
records nothing.

An item matches when the typed text begins a word of its name, of one of its alternate names in
force, or of the name of the kit definition that holds it (LOC-3), ignoring case and accents
(`aliases.fold`). [P] At least MIN_QUERY characters are needed, and at most MAX_RESULTS results
are returned, in the vehicle's place order and then by item name (LOC-4). The place order is the
vehicle's own (CFG-2, `positions.positions`): its compartments in their display order, then its
systems in theirs, then Not placed.
"""

import unicodedata
from dataclasses import dataclass, replace

from cya.attention.checklist import vehicle_label_rows
from cya.checklists.aliases import fold, names_in_force
from cya.checklists.models import Compartment, KitInstance, VehicleSystem
from cya.kits import positions
from cya.kits.models import KitDefinition, KitInstanceDefinition

MIN_QUERY = 2  # [P] LOC-3: characters needed before a search runs
MAX_QUERY = 100  # longer text is cut; no item, alternate or kit name is longer than 200
MAX_RESULTS = 50  # [P] LOC-4
NOT_PLACED = "Not placed"


@dataclass(frozen=True)
class Part:
    """A run of text, marked when it is the matched text (LOC-4: highlighted)."""

    text: str
    marked: bool = False


@dataclass(frozen=True)
class Found:
    """One place an item is kept on the vehicle, and how it matched."""

    item_id: str
    kit_id: str | None
    item_requirement_id: str | None
    place_id: str | None  # the compartment or system revision it is at now; None when Not placed
    place: tuple  # Parts: the compartment or system, or Not placed
    kit: tuple | None  # Parts of the kit's name, for an item in a kit
    instance: str | None  # which kit instance, when the vehicle has more than one of that kit
    item: tuple  # Parts of the item's name
    alias: tuple | None  # Parts of the alternate name that matched, shown beside the item
    # Every revision id of that same place (its stable slot). A session's checklist is pinned to
    # when it opened, and a rename, reorder or retirement since gives the place a new revision:
    # a pinned row at any of these is at the same place (LOC-6). Empty when Not placed.
    place_ids: tuple = ()

    @property
    def path_text(self):
        """The location path as plain text, e.g. "Cab › Airway Kit › Oxygen mask"."""
        steps = ["".join(p.text for p in self.place)]
        if self.kit:
            kit = "".join(p.text for p in self.kit)
            steps.append(f"{kit} ({self.instance})" if self.instance else kit)
        steps.append("".join(p.text for p in self.item))
        return " › ".join(steps)


@dataclass(frozen=True)
class SearchResult:
    query: str
    too_short: bool
    results: tuple
    total: int

    @property
    def more(self):
        return self.total > len(self.results)


def folded_with_origin(text):
    """(fold(text), origin): origin[i] is the index in `text` of the character that gave the
    folded string's character i, so a match found in the folded text can be marked in the text
    as it is shown. The folded string is exactly `fold(text)`."""
    out, origin, space = [], [], False
    for index, ch in enumerate(text):
        for part in unicodedata.normalize("NFKD", ch):
            if unicodedata.combining(part):
                continue
            for folded in part.casefold():
                if folded.isspace():
                    space = bool(out)
                    continue
                if space:
                    out.append(" ")
                    origin.append(index)
                    space = False
                out.append(folded)
                origin.append(index)
    return "".join(out), origin


def _match(query, text):
    """The Parts of `text` with each place `query` (folded) begins a word marked, or None."""
    if not text:
        return None
    folded, origin = folded_with_origin(text)
    spans, start = [], 0
    while True:
        at = folded.find(query, start)
        if at < 0:
            break
        if at == 0 or not folded[at - 1].isalnum():
            spans.append((origin[at], origin[at + len(query) - 1] + 1))
            start = at + len(query)
        else:
            start = at + 1
    if not spans:
        return None
    parts, last = [], 0
    for begin, end in spans:
        if begin < last:
            continue
        if begin > last:
            parts.append(Part(text[last:begin]))
        parts.append(Part(text[begin:end], marked=True))
        last = end
    if last < len(text):
        parts.append(Part(text[last:]))
    return tuple(parts)


def _plain(text):
    return (Part(text),)


def _kit_names(organization_id, kit_ids):
    """({kit id: kit name}, {kit id: instance label}, {kit id: definition id}). A kit's name is
    its kit definition's (LOC-3); an instance made before kit definitions (KDEF-8) has no
    definition and is named by its own label."""
    instances = dict(
        KitInstance.objects.filter(organization_id=organization_id, pk__in=kit_ids).values_list(
            "pk", "label"
        )
    )
    instances = {str(k): v for k, v in instances.items()}
    definitions = {
        str(kit): str(definition)
        for kit, definition in KitInstanceDefinition.objects.filter(
            organization_id=organization_id, kit_id__in=kit_ids
        ).values_list("kit_id", "definition_id")
    }
    labels = {
        str(pk): label
        for pk, label in KitDefinition.objects.filter(
            organization_id=organization_id, pk__in=set(definitions.values())
        ).values_list("pk", "label")
    }
    names = {
        kit: labels.get(definitions.get(kit, ""), instances.get(kit, "Kit")) for kit in kit_ids
    }
    return names, instances, definitions


def _presence_items(organization_id):
    """The items kit presence lines count (KDEF-12): not kept anywhere, so never searched."""
    return {
        str(pk)
        for pk in KitDefinition.objects.filter(organization_id=organization_id).values_list(
            "presence_item_id", flat=True
        )
    }


def _place_order(organization_id, vehicle_id):
    """{place id: rank}: compartments, then systems, each in display order, then Not placed.

    The ids are the revisions in force now, as the layout rows carry them (overlay.py). Not placed
    is ranked two after the last listed place, leaving the rank between for an unlisted place.
    """
    order = {}
    for kind in ("COMPARTMENT", "SYSTEM"):
        for revision, _key in positions.positions(organization_id, vehicle_id, kind):
            order.setdefault(str(revision.pk), len(order))
    order[NOT_PLACED] = len(order) + 1
    return order


def search_vehicle(organization_id, vehicle_id, text):
    """The items on the vehicle that `text` finds (LOC-2 to LOC-4).

    Raises ChecklistQueryError (a ValueError) for an unknown vehicle and DatabaseError when the
    layout cannot be read; the caller answers those without a partial list.
    """
    organization_id, vehicle_id = str(organization_id), str(vehicle_id)
    query = fold(text if isinstance(text, str) else "")[:MAX_QUERY]
    if len(query) < MIN_QUERY:
        return SearchResult(query=query, too_short=True, results=(), total=0)
    rows = vehicle_label_rows(organization_id, vehicle_id, layout_only=True)
    presence = _presence_items(organization_id)
    rows = [row for row in rows if str(row.item_id) not in presence]
    kit_ids = sorted({str(row.kit_id) for row in rows if row.kit_id})
    kit_names, instance_labels, definitions = (
        _kit_names(organization_id, kit_ids) if kit_ids else ({}, {}, {})
    )
    per_kit = {}
    for kit in kit_ids:
        per_kit.setdefault(definitions.get(kit, kit), []).append(kit)
    aliases = names_in_force(organization_id, {str(row.item_id) for row in rows})
    places = _place_order(organization_id, vehicle_id)
    found = []
    for row in rows:
        place_key = str(row.compartment_id or row.system_id or NOT_PLACED)
        # A place the vehicle's positions do not list (a revision taking effect between the two
        # reads, say) sorts after every listed place and before Not placed.
        rank = places.get(place_key, places[NOT_PLACED] - 1)
        item_id = str(row.item_id)
        kit = str(row.kit_id) if row.kit_id else None
        item_parts = _match(query, row.item_label)
        alias_parts = None
        if item_parts is None:
            for name in aliases.get(item_id, ()):
                alias_parts = _match(query, name)
                if alias_parts:
                    break
        kit_parts = None
        if kit:
            kit_parts = _match(query, kit_names.get(kit, "Kit"))
        if item_parts is None and alias_parts is None and kit_parts is None:
            continue
        place = row.compartment_label or row.system_label or NOT_PLACED
        instance = None
        if kit and len(per_kit.get(definitions.get(kit, kit), ())) > 1:
            instance = instance_labels.get(kit)
        found.append(
            (
                (
                    rank,
                    fold(row.item_label),
                    fold(kit_names.get(kit, "")) if kit else "",
                    kit or "",
                ),
                Found(
                    item_id=item_id,
                    kit_id=kit,
                    item_requirement_id=None if kit else row.item_requirement_id,
                    place_id=(
                        None
                        if getattr(row, "not_placed", False)
                        else str(row.compartment_id or row.system_id or "") or None
                    ),
                    place=_plain(place),
                    kit=(kit_parts or _plain(kit_names.get(kit, "Kit"))) if kit else None,
                    instance=instance,
                    item=item_parts or _plain(row.item_label),
                    alias=alias_parts,
                ),
            )
        )
    found.sort(key=lambda pair: pair[0])
    shown = [entry for _key, entry in found[:MAX_RESULTS]]
    same = _same_place(organization_id, vehicle_id, {e.place_id for e in shown if e.place_id})
    return SearchResult(
        query=query,
        too_short=False,
        results=tuple(replace(e, place_ids=same.get(e.place_id, ())) for e in shown),
        total=len(found),
    )


def _same_place(organization_id, vehicle_id, revision_ids):
    """Map each compartment or system revision id to every revision id of its stable slot."""
    if not revision_ids:
        return {}
    result = {}
    for model in (Compartment, VehicleSystem):
        scope = model.objects.filter(organization_id=organization_id, vehicle_id=vehicle_id)
        slot_of = dict(scope.filter(pk__in=revision_ids).values_list("pk", "stable_slot_id"))
        if not slot_of:
            continue
        revisions = {}
        for pk, slot in scope.filter(stable_slot_id__in=set(slot_of.values())).values_list(
            "pk", "stable_slot_id"
        ):
            revisions.setdefault(slot, []).append(str(pk))
        for pk, slot in slot_of.items():
            result[str(pk)] = tuple(sorted(revisions.get(slot, [str(pk)])))
    return result
